import hmac
import os
import re
import secrets
import smtplib
import sqlite3
import sys
import time
import unicodedata
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from functools import wraps
from pathlib import Path, PurePosixPath

from flask import Flask, abort, jsonify, request, send_from_directory, session
from werkzeug.security import check_password_hash

import images

BASE_DIR = Path(__file__).parent      # server/
SITE_DIR = BASE_DIR.parent            # project root — the static site
ENV_PATH = BASE_DIR / ".env"


def load_env(path):
    """Read server/.env into the environment.

    Deliberately tiny so the app keeps its two-package dependency list.
    Uses setdefault so a real environment variable (systemd's
    EnvironmentFile, a shell export) always beats the file.
    """
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_env(ENV_PATH)

# The clients tables live alongside bookings in the same SQLite file. The
# name is historical — renaming it would strand the bookings already there.
# ROKOSHOTS_DB overrides it; the test suite points it at a temp file.
DB_PATH = Path(os.environ.get("ROKOSHOTS_DB") or BASE_DIR / "bookings.db")

# Uploads live outside the repository. Derivatives are served from here as
# a fallback behind optimized/, so an uploaded photo and one that shipped
# with the site share a single URL shape and the pages need no special
# casing. Nothing in this tree is ever committed.
UPLOAD_DIR = Path(os.environ.get("ROKOSHOTS_UPLOADS") or BASE_DIR / "uploads")
UPLOAD_FULL = UPLOAD_DIR / "full"
UPLOAD_THUMB = UPLOAD_DIR / "thumb"
UPLOAD_LOGOS = UPLOAD_DIR / "logos"
for _d in (UPLOAD_FULL, UPLOAD_THUMB, UPLOAD_LOGOS):
    _d.mkdir(parents=True, exist_ok=True)

LOGO_URL_PREFIX = "uploads/logos/"

# --dev relaxes exactly one thing: the Secure flag on the session cookie,
# which a browser will not return over plain http://localhost.
DEV_MODE = "--dev" in sys.argv

app = Flask(__name__, static_folder=None)

SECRET_KEY = os.environ.get("SECRET_KEY")
if not SECRET_KEY:
    if DEV_MODE:
        # Throwaway key: logins stop working on every restart, which is
        # obvious enough in development and safe by default.
        SECRET_KEY = secrets.token_hex(32)
        print("WARNING: no SECRET_KEY set — using a throwaway key for this run.")
        print("         Run: server/venv/bin/python server/set_password.py\n")
    else:
        raise SystemExit(
            "SECRET_KEY is not set.\n"
            "Run: server/venv/bin/python server/set_password.py"
        )

ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL", "").strip().lower()
ADMIN_PASSWORD_HASH = os.environ.get("ADMIN_PASSWORD_HASH", "")

app.secret_key = SECRET_KEY
app.config.update(
    SESSION_COOKIE_NAME="rk_session",
    SESSION_COOKIE_HTTPONLY=True,            # unreadable from JavaScript
    SESSION_COOKIE_SAMESITE="Strict",        # not sent on cross-site requests
    SESSION_COOKIE_SECURE=(not DEV_MODE),    # HTTPS-only outside --dev
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
    # Headroom over the 40 MB per-file cap for multipart framing. Only the
    # upload routes are allowed to use it — see limit_body_size below.
    MAX_CONTENT_LENGTH=images.MAX_UPLOAD_BYTES + 2 * 1024 * 1024,
)

JSON_BODY_LIMIT = 1 * 1024 * 1024
UPLOAD_ENDPOINTS = {"upload_photo", "upload_logo"}


@app.before_request
def limit_body_size():
    """Keep the large-body allowance scoped to the upload routes.

    MAX_CONTENT_LENGTH is global, so without this every JSON endpoint
    would also accept a 40 MB body.
    """
    if request.endpoint in UPLOAD_ENDPOINTS:
        return None
    length = request.content_length
    if length is not None and length > JSON_BODY_LIMIT:
        return jsonify(error="Request body is too large."), 413
    return None


# --------------------------------------------------------------------------- #
# Login rate limiting
#
# In-process and per-IP. Two consequences worth knowing: the counters reset
# when the process restarts, and under gunicorn's `-w 2` each worker keeps
# its own tally, so the real-world ceiling is attempts x workers. That is
# fine for one admin account behind a slow scrypt hash; a shared store
# (Redis) is the upgrade if this ever guards more than one user.
# --------------------------------------------------------------------------- #
LOGIN_MAX_ATTEMPTS = 5
LOGIN_WINDOW_SECONDS = 15 * 60

_failed_logins = defaultdict(list)


def client_ip():
    # X-Forwarded-For is attacker-controlled unless a proxy we own rewrites
    # it, so it is only consulted when explicitly enabled.
    if os.environ.get("TRUST_PROXY") == "1":
        forwarded = request.headers.get("X-Forwarded-For", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
    return request.remote_addr or "unknown"


def _recent_failures(ip, now):
    attempts = [t for t in _failed_logins[ip] if now - t < LOGIN_WINDOW_SECONDS]
    if attempts:
        _failed_logins[ip] = attempts
    else:
        _failed_logins.pop(ip, None)
    return attempts


def login_retry_after(ip):
    """Seconds the caller must wait, or 0 if they may try now."""
    now = time.monotonic()

    # Opportunistic prune so a flood of unique IPs cannot grow this forever.
    if len(_failed_logins) > 1024:
        for stale_ip in [k for k in _failed_logins if not _recent_failures(k, now)]:
            _failed_logins.pop(stale_ip, None)

    attempts = _recent_failures(ip, now)
    if len(attempts) < LOGIN_MAX_ATTEMPTS:
        return 0
    return max(1, int(attempts[0] + LOGIN_WINDOW_SECONDS - now))


# --------------------------------------------------------------------------- #
# CSRF — synchroniser token.
#
# The token lives in the signed session cookie and must be echoed back in a
# header. A cross-site page can make the browser send the cookie but cannot
# read it to set the header, and cannot set a custom header without a CORS
# preflight this app never grants.
# --------------------------------------------------------------------------- #
def issue_csrf():
    token = session.get("csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        session["csrf"] = token
    return token


def require_csrf():
    sent = request.headers.get("X-CSRF-Token", "")
    stored = session.get("csrf", "")
    if not stored or not sent or not hmac.compare_digest(sent, stored):
        abort(403, description="Invalid or missing CSRF token")


def login_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not session.get("auth"):
            return jsonify(error="Authentication required"), 401
        return view(*args, **kwargs)
    return wrapper


# --------------------------------------------------------------------------- #
# Auth endpoints
# --------------------------------------------------------------------------- #
@app.get("/api/session")
def read_session():
    """Who am I, and what CSRF token should I send? Safe to call anonymously."""
    return jsonify(
        authenticated=bool(session.get("auth")),
        email=session.get("email"),
        configured=bool(ADMIN_PASSWORD_HASH),
        csrfToken=issue_csrf(),
    )


@app.post("/api/login")
def login():
    require_csrf()

    if not ADMIN_PASSWORD_HASH:
        return jsonify(
            error="Admin login is not configured. Run server/set_password.py."
        ), 503

    ip = client_ip()
    retry_after = login_retry_after(ip)
    if retry_after:
        response = jsonify(
            error="Too many failed attempts. Try again later.",
            retryAfter=retry_after,
        )
        response.headers["Retry-After"] = str(retry_after)
        return response, 429

    data = request.get_json(silent=True) or {}
    email = str(data.get("email", "")).strip().lower()
    password = str(data.get("password", ""))

    # Both checks run every time: returning early on a bad email would make
    # wrong-email and wrong-password take measurably different amounts of
    # time, which leaks whether the email is the right one.
    email_ok = hmac.compare_digest(email, ADMIN_EMAIL) if ADMIN_EMAIL else True
    password_ok = check_password_hash(ADMIN_PASSWORD_HASH, password)

    if not (email_ok and password_ok):
        _failed_logins[client_ip()].append(time.monotonic())
        remaining = max(0, LOGIN_MAX_ATTEMPTS - len(_recent_failures(ip, time.monotonic())))
        # One message for both failure modes — no account enumeration.
        return jsonify(
            error="Incorrect email or password.",
            attemptsRemaining=remaining,
        ), 401

    _failed_logins.pop(ip, None)
    session.clear()                 # drop any pre-login session contents
    session["auth"] = True
    session["email"] = email or ADMIN_EMAIL
    session.permanent = True
    return jsonify(
        authenticated=True,
        email=session["email"],
        csrfToken=issue_csrf(),     # fresh token now that privilege changed
    )


@app.post("/api/logout")
def logout():
    require_csrf()
    session.clear()
    return jsonify(authenticated=False, csrfToken=issue_csrf())


@app.get("/api/admin/ping")
@login_required
def admin_ping():
    return jsonify(ok=True, email=session.get("email"))


# --------------------------------------------------------------------------- #
# Clients
#
# Listing is public so the site can render the Clients page from it. Every
# write needs both a session and a matching CSRF token.
# --------------------------------------------------------------------------- #
MAX_NAME = 120
MAX_LOGO = 300
MAX_FILENAME = 200
MAX_PHOTOS = 80

# svg is deliberately absent: logos that ship with the repo may be .svg,
# but nothing new is accepted in that format.
LOGO_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.(jpg|jpeg|png|webp|svg)$", re.I)


def slugify(name):
    """Stable key used to make the seed import idempotent.

    Accents are folded and apostrophes dropped outright so that
    "Simon's burger" and "Simon's burger" land on the same slug rather
    than differing by one curly quote.
    """
    folded = unicodedata.normalize("NFKD", str(name))
    folded = "".join(ch for ch in folded if not unicodedata.combining(ch))
    folded = folded.replace("'", "").replace("’", "")
    slug = re.sub(r"[^a-z0-9]+", "-", folded.lower()).strip("-")
    return slug or "client"


def unique_slug(conn, name, exclude_id=None):
    base = slugify(name)
    candidate = base
    n = 2
    while True:
        row = conn.execute(
            "SELECT id FROM clients WHERE slug = ? AND id IS NOT ?",
            (candidate, exclude_id),
        ).fetchone()
        if row is None:
            return candidate
        candidate = f"{base}-{n}"
        n += 1


def parse_client_payload(data, partial=False):
    """Validate an incoming client body. Returns (fields, error)."""
    fields = {}

    if "name" in data or not partial:
        name = str(data.get("name", "")).strip()
        if not name:
            return None, "Name is required."
        if len(name) > MAX_NAME:
            return None, f"Name must be {MAX_NAME} characters or fewer."
        fields["name"] = name

    if "logo" in data:
        logo = data.get("logo")
        logo = str(logo).strip() if logo not in (None, "") else None
        if logo and len(logo) > MAX_LOGO:
            return None, "Logo path is too long."
        # Two shapes are legitimate: a bare filename for the logos that
        # ship with the repo, and an uploads/logos/ path for one we
        # generated. Anything else is a traversal attempt.
        if logo and not (
            LOGO_FILENAME_RE.match(logo)
            or (
                logo.startswith(LOGO_URL_PREFIX)
                and LOGO_FILENAME_RE.match(logo[len(LOGO_URL_PREFIX):])
            )
        ):
            return None, "Invalid logo path."
        fields["logo"] = logo

    if "photos" in data:
        raw = data.get("photos") or []
        if not isinstance(raw, list):
            return None, "Photos must be a list."
        if len(raw) > MAX_PHOTOS:
            return None, f"A client can have at most {MAX_PHOTOS} photos."
        photos = []
        for item in raw:
            # Accept both "file.jpg" and {"file": "file.jpg"}.
            filename = item.get("file") if isinstance(item, dict) else item
            filename = str(filename or "").strip()
            if not filename:
                return None, "Every photo needs a filename."
            if len(filename) > MAX_FILENAME:
                return None, "Photo filename is too long."
            if "/" in filename or "\\" in filename or filename.startswith("."):
                return None, f"Invalid photo filename: {filename}"
            photos.append(filename)
        fields["photos"] = photos

    return fields, None


def fetch_clients(conn):
    rows = conn.execute(
        "SELECT * FROM clients ORDER BY position ASC, id ASC"
    ).fetchall()
    photos = defaultdict(list)
    for photo in conn.execute(
        "SELECT client_id, filename FROM client_photos "
        "ORDER BY client_id ASC, position ASC, id ASC"
    ):
        photos[photo["client_id"]].append(photo["filename"])
    return [
        {
            "id": row["id"],
            "name": row["name"],
            "slug": row["slug"],
            "logo": row["logo"],
            "position": index,
            "photos": photos[row["id"]],
        }
        for index, row in enumerate(rows)
    ]


def is_managed_upload(filename):
    """True only for a file this server generated and stores under uploads/.

    The check is on the resolved path, so a crafted name cannot walk out of
    the upload directory and reach a repo image.
    """
    name = str(filename)
    if not name or "/" in name or "\\" in name or name.startswith("."):
        return False
    for folder in (UPLOAD_FULL, UPLOAD_THUMB):
        candidate = (folder / name).resolve()
        if candidate.parent == folder.resolve() and candidate.is_file():
            return True
    return False


def delete_upload_files(filenames):
    """Remove derivatives for uploads only. Repo images are never touched."""
    for name in filenames:
        if not is_managed_upload(name):
            continue
        for folder in (UPLOAD_FULL, UPLOAD_THUMB):
            path = (folder / name).resolve()
            if path.parent == folder.resolve() and path.is_file():
                try:
                    path.unlink()
                except OSError as exc:
                    app.logger.warning("Could not delete %s: %s", path, exc)


def delete_logo_file(logo):
    """Only logos we generated live under uploads/logos/."""
    if not logo or not str(logo).startswith(LOGO_URL_PREFIX):
        return
    name = str(logo)[len(LOGO_URL_PREFIX):]
    if not name or "/" in name or "\\" in name or name.startswith("."):
        return
    path = (UPLOAD_LOGOS / name).resolve()
    if path.parent == UPLOAD_LOGOS.resolve() and path.is_file():
        try:
            path.unlink()
        except OSError as exc:
            app.logger.warning("Could not delete %s: %s", path, exc)


def orphaned_uploads(conn, filenames, keep_client_id=None):
    """Of `filenames`, those that are uploads no longer referenced anywhere."""
    orphans = []
    for name in filenames:
        if not is_managed_upload(name):
            continue
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM client_photos"
            " WHERE filename = ? AND (? IS NULL OR client_id != ?)",
            (name, keep_client_id, keep_client_id),
        ).fetchone()
        if row["n"] == 0:
            orphans.append(name)
    return orphans


def replace_photos(conn, client_id, filenames):
    """Swap a client's photo rows, cleaning up uploads that fall out.

    A filename only counts as ours if it actually sits in the upload
    directory, so the repo's own images survive any edit.
    """
    previous = [
        row["filename"]
        for row in conn.execute(
            "SELECT filename FROM client_photos WHERE client_id = ?", (client_id,)
        )
    ]
    conn.execute("DELETE FROM client_photos WHERE client_id = ?", (client_id,))
    conn.executemany(
        "INSERT INTO client_photos (client_id, filename, position, uploaded)"
        " VALUES (?, ?, ?, ?)",
        [
            (client_id, name, i, 1 if is_managed_upload(name) else 0)
            for i, name in enumerate(filenames)
        ],
    )
    dropped = set(previous) - set(filenames)
    if dropped:
        delete_upload_files(orphaned_uploads(conn, dropped))


def renumber(conn):
    """Collapse positions back to a contiguous 0..n-1 run."""
    rows = conn.execute(
        "SELECT id FROM clients ORDER BY position ASC, id ASC"
    ).fetchall()
    conn.executemany(
        "UPDATE clients SET position = ? WHERE id = ?",
        [(i, row["id"]) for i, row in enumerate(rows)],
    )


@app.get("/api/clients")
def list_clients():
    conn = get_db()
    try:
        return jsonify(clients=fetch_clients(conn))
    finally:
        conn.close()


@app.post("/api/clients")
@login_required
def create_client():
    require_csrf()
    data = request.get_json(silent=True) or {}
    fields, error = parse_client_payload(data)
    if error:
        return jsonify(error=error), 400

    conn = get_db()
    try:
        with conn:
            total = conn.execute("SELECT COUNT(*) AS n FROM clients").fetchone()["n"]
            position = data.get("position")
            try:
                position = int(position)
            except (TypeError, ValueError):
                position = total
            position = max(0, min(position, total))

            # Open a gap at the requested slot.
            conn.execute(
                "UPDATE clients SET position = position + 1 WHERE position >= ?",
                (position,),
            )
            now = datetime.now(timezone.utc).isoformat()
            cur = conn.execute(
                "INSERT INTO clients (name, slug, logo, position, created_at, updated_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (
                    fields["name"],
                    unique_slug(conn, fields["name"]),
                    fields.get("logo"),
                    position,
                    now,
                    now,
                ),
            )
            client_id = cur.lastrowid
            replace_photos(conn, client_id, fields.get("photos", []))
            renumber(conn)
        return jsonify(client=find_client(conn, client_id)), 201
    finally:
        conn.close()


def find_client(conn, client_id):
    for client in fetch_clients(conn):
        if client["id"] == client_id:
            return client
    return None


@app.put("/api/clients/<int:client_id>")
@login_required
def update_client(client_id):
    require_csrf()
    data = request.get_json(silent=True) or {}
    fields, error = parse_client_payload(data, partial=True)
    if error:
        return jsonify(error=error), 400

    conn = get_db()
    try:
        exists = conn.execute(
            "SELECT id FROM clients WHERE id = ?", (client_id,)
        ).fetchone()
        if exists is None:
            return jsonify(error="Client not found."), 404

        with conn:
            if "name" in fields:
                conn.execute(
                    "UPDATE clients SET name = ?, slug = ? WHERE id = ?",
                    (fields["name"], unique_slug(conn, fields["name"], client_id), client_id),
                )
            if "logo" in fields:
                old_logo = conn.execute(
                    "SELECT logo FROM clients WHERE id = ?", (client_id,)
                ).fetchone()["logo"]
                conn.execute(
                    "UPDATE clients SET logo = ? WHERE id = ?",
                    (fields["logo"], client_id),
                )
                # A replaced or cleared logo leaves its file behind otherwise.
                if old_logo and old_logo != fields["logo"]:
                    still_used = conn.execute(
                        "SELECT COUNT(*) AS n FROM clients WHERE logo = ?", (old_logo,)
                    ).fetchone()["n"]
                    if still_used == 0:
                        delete_logo_file(old_logo)
            if "photos" in fields:
                replace_photos(conn, client_id, fields["photos"])

            if "position" in data:
                try:
                    target = int(data["position"])
                except (TypeError, ValueError):
                    target = None
                if target is not None:
                    order = [
                        row["id"]
                        for row in conn.execute(
                            "SELECT id FROM clients ORDER BY position ASC, id ASC"
                        )
                    ]
                    order.remove(client_id)
                    order.insert(max(0, min(target, len(order))), client_id)
                    conn.executemany(
                        "UPDATE clients SET position = ? WHERE id = ?",
                        [(i, cid) for i, cid in enumerate(order)],
                    )

            conn.execute(
                "UPDATE clients SET updated_at = ? WHERE id = ?",
                (datetime.now(timezone.utc).isoformat(), client_id),
            )
            renumber(conn)
        return jsonify(client=find_client(conn, client_id))
    finally:
        conn.close()


@app.delete("/api/clients/<int:client_id>")
@login_required
def delete_client(client_id):
    require_csrf()
    conn = get_db()
    try:
        row = conn.execute(
            "SELECT logo FROM clients WHERE id = ?", (client_id,)
        ).fetchone()
        if row is None:
            return jsonify(error="Client not found."), 404
        photos = [
            r["filename"]
            for r in conn.execute(
                "SELECT filename FROM client_photos WHERE client_id = ?", (client_id,)
            )
        ]

        with conn:
            conn.execute("DELETE FROM clients WHERE id = ?", (client_id,))
            renumber(conn)
            # After the rows are gone, so the "still referenced?" check sees
            # the post-delete state. Repo images are filtered out by
            # is_managed_upload and survive untouched.
            orphans = orphaned_uploads(conn, photos)
            logo_in_use = conn.execute(
                "SELECT COUNT(*) AS n FROM clients WHERE logo = ?", (row["logo"],)
            ).fetchone()["n"] if row["logo"] else 1

        delete_upload_files(orphans)
        if row["logo"] and logo_in_use == 0:
            delete_logo_file(row["logo"])
        return jsonify(deleted=client_id)
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# Uploads
# --------------------------------------------------------------------------- #
@app.post("/api/uploads/photo")
@login_required
def upload_photo():
    require_csrf()
    upload = request.files.get("file")
    if upload is None:
        return jsonify(error="No file was sent."), 400
    try:
        data = images.read_upload(upload.stream)
        filename = images.process_photo(data, UPLOAD_FULL, UPLOAD_THUMB)
    except images.UploadError as exc:
        return jsonify(error=str(exc)), 400
    except Exception:
        app.logger.exception("Photo upload failed")
        return jsonify(error="That image could not be processed."), 500
    return jsonify(filename=filename), 201


@app.post("/api/uploads/logo")
@login_required
def upload_logo():
    require_csrf()
    upload = request.files.get("file")
    if upload is None:
        return jsonify(error="No file was sent."), 400
    try:
        data = images.read_upload(upload.stream)
        filename = images.process_logo(data, UPLOAD_LOGOS)
    except images.UploadError as exc:
        return jsonify(error=str(exc)), 400
    except Exception:
        app.logger.exception("Logo upload failed")
        return jsonify(error="That image could not be processed."), 500
    return jsonify(logo=LOGO_URL_PREFIX + filename), 201


@app.post("/api/clients/reorder")
@login_required
def reorder_clients():
    require_csrf()
    data = request.get_json(silent=True) or {}
    order = data.get("order")
    if not isinstance(order, list) or not order:
        return jsonify(error="Send an 'order' list of client ids."), 400

    try:
        order = [int(cid) for cid in order]
    except (TypeError, ValueError):
        return jsonify(error="Client ids must be integers."), 400

    if len(set(order)) != len(order):
        return jsonify(error="Duplicate ids in order."), 400

    conn = get_db()
    try:
        known = {row["id"] for row in conn.execute("SELECT id FROM clients")}
        # Reject a partial list outright: silently appending the missing
        # ones would reshuffle rows the caller never saw.
        if set(order) != known:
            return jsonify(
                error="Order must list every client exactly once.",
                expected=len(known),
                received=len(order),
            ), 400

        with conn:
            conn.executemany(
                "UPDATE clients SET position = ? WHERE id = ?",
                [(i, cid) for i, cid in enumerate(order)],
            )
        return jsonify(clients=fetch_clients(conn))
    finally:
        conn.close()


# --------------------------------------------------------------------------- #
# Bookings (unchanged)
# --------------------------------------------------------------------------- #
def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    # Off by default in SQLite, and the photo cascade depends on it.
    conn.execute("PRAGMA foreign_keys = ON")
    init_db(conn)
    return conn


def init_db(conn):
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS bookings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            name TEXT NOT NULL,
            email TEXT NOT NULL,
            phone TEXT,
            company TEXT,
            project_type TEXT,
            location TEXT,
            shoot_date TEXT NOT NULL,
            shoot_time TEXT NOT NULL,
            duration_hours INTEGER,
            message TEXT
        );

        CREATE TABLE IF NOT EXISTS clients (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            slug TEXT NOT NULL UNIQUE,
            -- Which clients.js entry this row came from, or NULL if it was
            -- created in the dashboard. Identity for the seed import lives
            -- here rather than on `slug`, because slug follows the name and
            -- renaming an imported client would otherwise make the next
            -- import treat it as missing and insert a duplicate.
            seed_key TEXT,
            logo TEXT,
            position INTEGER NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS client_photos (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            client_id INTEGER NOT NULL
                REFERENCES clients(id) ON DELETE CASCADE,
            filename TEXT NOT NULL,
            position INTEGER NOT NULL,
            -- 1 = we generated this file and own it, so deleting the row
            -- may delete the file. 0 = an image that ships with the repo;
            -- its file is never touched.
            uploaded INTEGER NOT NULL DEFAULT 0
        );

        CREATE INDEX IF NOT EXISTS idx_clients_position
            ON clients(position);
        CREATE INDEX IF NOT EXISTS idx_photos_client
            ON client_photos(client_id, position);
    """)

    # Pick up seed_key on a clients table created before it existed.
    columns = {row[1] for row in conn.execute("PRAGMA table_info(clients)")}
    if "seed_key" not in columns:
        conn.execute("ALTER TABLE clients ADD COLUMN seed_key TEXT")

    photo_columns = {row[1] for row in conn.execute("PRAGMA table_info(client_photos)")}
    if "uploaded" not in photo_columns:
        # Existing rows all predate uploads, so the 0 default is correct:
        # they point at repo images that must never be deleted.
        conn.execute(
            "ALTER TABLE client_photos ADD COLUMN uploaded INTEGER NOT NULL DEFAULT 0"
        )

    # Partial index: many dashboard-created clients hold NULL, but no two
    # rows may claim the same clients.js entry.
    conn.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_clients_seed_key"
        " ON clients(seed_key) WHERE seed_key IS NOT NULL"
    )


REQUIRED_FIELDS = ("name", "email")


def send_notification_email(booking):
    host = os.environ.get("SMTP_HOST", "smtp.gmail.com")
    port = int(os.environ.get("SMTP_PORT", "587"))
    user = os.environ.get("SMTP_USER")
    password = os.environ.get("SMTP_PASSWORD")
    notify_to = os.environ.get("NOTIFY_EMAIL")

    if not all([user, password, notify_to]):
        print("Email not sent: SMTP env vars missing")
        return

    msg = EmailMessage()
    msg["Subject"] = f"New shoot reservation request from {booking['name']}"
    msg["From"] = user
    msg["To"] = notify_to
    msg["Reply-To"] = booking["email"]
    msg.set_content(
        f"Name: {booking['name']}\n"
        f"Email: {booking['email']}\n"
        f"Phone: {booking['phone']}\n"
        f"Company: {booking['company']}\n"
        f"Project type: {booking['project_type']}\n"
        f"Location: {booking['location']}\n"
        f"Date: {booking['shoot_date']}\n"
        f"Time: {booking['shoot_time']}\n"
        f"Duration: {booking['duration_hours']} hour(s)\n"
        f"Message: {booking['message']}\n"
    )

    try:
        with smtplib.SMTP(host, port, timeout=10) as server:
            server.starttls()
            server.login(user, password)
            server.send_message(msg)
        print(f"Email sent successfully to {notify_to}")
    except Exception as exc:
        print(f"Failed to send notification email: {exc}")


@app.post("/api/bookings")
def create_booking():
    data = request.get_json(silent=True) or {}

    missing = [f for f in REQUIRED_FIELDS if not str(data.get(f, "")).strip()]
    if missing:
        return jsonify(error=f"Missing required fields: {', '.join(missing)}"), 400

    try:
        duration = int(data.get("duration") or 1)
    except (TypeError, ValueError):
        duration = 1

    booking = {
        "name": str(data["name"]).strip(),
        "email": str(data["email"]).strip(),
        "phone": str(data.get("phone", "")).strip(),
        "company": str(data.get("company", "")).strip(),
        "project_type": str(data.get("projectType", "")).strip(),
        "location": str(data.get("location", "")).strip(),
        "shoot_date": str(data.get("date", "")).strip(),
        "shoot_time": str(data.get("time", "")).strip(),
        "duration_hours": duration,
        "message": str(data.get("message", "")).strip(),
    }

    conn = get_db()
    with conn:
        cur = conn.execute(
            """INSERT INTO bookings
                (created_at, name, email, phone, company, project_type,
                 location, shoot_date, shoot_time, duration_hours, message)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                datetime.now(timezone.utc).isoformat(),
                booking["name"],
                booking["email"],
                booking["phone"],
                booking["company"],
                booking["project_type"],
                booking["location"],
                booking["shoot_date"],
                booking["shoot_time"],
                booking["duration_hours"],
                booking["message"],
            ),
        )
    conn.close()

    send_notification_email(booking)

    return jsonify(status="ok", id=cur.lastrowid), 201


@app.get("/api/health")
def health():
    return jsonify(status="ok")


# --------------------------------------------------------------------------- #
# Static site
#
# Serving the pages and the API from one origin is what lets a SameSite=Strict
# cookie work at all. The allowlist below matters: the site files sit in the
# repository root, one level above server/.env and server/bookings.db.
# --------------------------------------------------------------------------- #
ALLOWED_SUFFIXES = {
    ".html", ".css", ".js", ".json", ".txt", ".ico", ".map",
    ".svg", ".jpg", ".jpeg", ".png", ".gif", ".webp", ".avif",
    ".woff", ".woff2", ".ttf",
}
BLOCKED_TOP_LEVEL = {"server", "node_modules"}


SAFE_ASSET = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*\.(jpg|jpeg|png|webp)$", re.I)


@app.get("/optimized/<any(thumb, full):kind>/<filename>")
def optimized_asset(kind, filename):
    """Repo images first, uploaded derivatives second.

    Sharing one URL space is what lets clients.js treat an uploaded photo
    and one that shipped with the site identically.
    """
    if not SAFE_ASSET.match(filename):
        abort(404)
    repo = SITE_DIR / "optimized" / kind
    if (repo / filename).is_file():
        return send_from_directory(repo, filename)
    uploads = UPLOAD_FULL if kind == "full" else UPLOAD_THUMB
    if (uploads / filename).is_file():
        return send_from_directory(uploads, filename)
    abort(404)


@app.get("/uploads/logos/<filename>")
def uploaded_logo(filename):
    if not SAFE_ASSET.match(filename):
        abort(404)
    if not (UPLOAD_LOGOS / filename).is_file():
        abort(404)
    return send_from_directory(UPLOAD_LOGOS, filename)


@app.get("/")
def index():
    return send_from_directory(SITE_DIR, "index.html")


@app.get("/<path:filename>")
def static_file(filename):
    path = PurePosixPath(filename)
    parts = path.parts
    if not parts:
        abort(404)
    # Blocks server/.env, server/bookings.db, .git/*, .claude/* and friends.
    if parts[0] in BLOCKED_TOP_LEVEL or any(part.startswith(".") for part in parts):
        abort(404)
    if path.suffix.lower() not in ALLOWED_SUFFIXES:
        abort(404)
    # send_from_directory rejects traversal outside SITE_DIR itself.
    return send_from_directory(SITE_DIR, filename)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8000"))
    if DEV_MODE:
        print("=" * 62)
        print("  RokoShots — site + API on http://127.0.0.1:%d" % port)
        print("  Admin dashboard: http://127.0.0.1:%d/admin.html" % port)
        print("")
        print("  DEV MODE: session cookie Secure flag is OFF so plain")
        print("  http://localhost works. Never use --dev in production.")
        if not ADMIN_PASSWORD_HASH:
            print("")
            print("  No password set yet. In another terminal run:")
            print("    server/venv/bin/python server/set_password.py")
        print("=" * 62)
    app.run(host="127.0.0.1", port=port, debug=False)
