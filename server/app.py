import hmac
import os
import secrets
import smtplib
import sqlite3
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from functools import wraps
from pathlib import Path, PurePosixPath

from flask import Flask, abort, jsonify, request, send_from_directory, session
from werkzeug.security import check_password_hash

BASE_DIR = Path(__file__).parent      # server/
SITE_DIR = BASE_DIR.parent            # project root — the static site
DB_PATH = BASE_DIR / "bookings.db"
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
    MAX_CONTENT_LENGTH=1 * 1024 * 1024,
)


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
    """Placeholder so the session check has something to protect.

    The real /api/clients routes replace this once the database lands.
    """
    return jsonify(ok=True, email=session.get("email"))


# --------------------------------------------------------------------------- #
# Bookings (unchanged)
# --------------------------------------------------------------------------- #
def get_db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute("""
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
        )
    """)
    return conn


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
