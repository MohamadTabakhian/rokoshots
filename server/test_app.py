#!/usr/bin/env python3
"""Tests for the RokoShots API.

    server/venv/bin/python server/test_app.py

Dependency-free on purpose — plain asserts and a tiny harness, so the
server keeps its three-package requirements list. Runs against a
throwaway SQLite file and injected credentials; your real server/.env
and bookings.db are never touched.
"""

import io
import os
import shutil
import sys
import tempfile
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SERVER_DIR))

# Must be set before app is imported: it reads these at module scope.
_tmp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp_db.close()
_tmp_uploads = tempfile.mkdtemp(prefix="rokoshots-uploads-")
os.environ["ROKOSHOTS_DB"] = _tmp_db.name
os.environ["ROKOSHOTS_UPLOADS"] = _tmp_uploads
os.environ["SECRET_KEY"] = "test-key-never-used-in-production"
os.environ["ADMIN_EMAIL"] = "info@rokoshots.hu"
os.environ["TRUST_PROXY"] = "0"

from werkzeug.security import generate_password_hash  # noqa: E402

PASSWORD = "CorrectHorse123"
os.environ["ADMIN_PASSWORD_HASH"] = generate_password_hash(PASSWORD, method="scrypt")

sys.argv = ["test_app.py", "--dev"]  # keeps the cookie usable over http

import app as server  # noqa: E402
import images  # noqa: E402
from import_clients import import_clients  # noqa: E402
from seed_clients import seed_clients  # noqa: E402
from PIL import Image  # noqa: E402

server.app.config.update(TESTING=True)

RESULTS = []


def check(name, condition, detail=""):
    RESULTS.append((name, bool(condition), str(detail)))


def reset_db():
    conn = server.get_db()
    with conn:
        conn.execute("DELETE FROM client_photos")
        conn.execute("DELETE FROM clients")
    conn.close()


def anon_client():
    return server.app.test_client()


def logged_in_client():
    """A test client with a session cookie and a current CSRF token."""
    c = server.app.test_client()
    token = c.get("/api/session").get_json()["csrfToken"]
    res = c.post(
        "/api/login",
        json={"email": "info@rokoshots.hu", "password": PASSWORD},
        headers={"X-CSRF-Token": token},
    )
    assert res.status_code == 200, res.get_json()
    return c, res.get_json()["csrfToken"]


def names_of(client):
    return [c["name"] for c in client.get("/api/clients").get_json()["clients"]]


# ===================================================================== #
# Auth
# ===================================================================== #
def test_auth():
    server._failed_logins.clear()
    c = anon_client()
    body = c.get("/api/session").get_json()
    check("session endpoint is public", body["authenticated"] is False)
    check("session reports configured", body["configured"] is True)
    token = body["csrfToken"]

    r = c.post("/api/login", json={"email": "info@rokoshots.hu", "password": PASSWORD})
    check("login without CSRF -> 403", r.status_code == 403, r.status_code)

    r = c.post("/api/login", json={"email": "info@rokoshots.hu", "password": "nope"},
               headers={"X-CSRF-Token": token})
    check("wrong password -> 401", r.status_code == 401, r.status_code)
    check("no account enumeration",
          r.get_json()["error"] == "Incorrect email or password.")

    r = c.post("/api/login", json={"email": "info@rokoshots.hu", "password": PASSWORD},
               headers={"X-CSRF-Token": token})
    check("correct credentials -> 200", r.status_code == 200, r.status_code)
    check("CSRF rotates on login", r.get_json()["csrfToken"] != token)
    cookie = r.headers.get("Set-Cookie", "")
    check("cookie HttpOnly", "HttpOnly" in cookie, cookie[:80])
    check("cookie SameSite=Strict", "SameSite=Strict" in cookie)

    r = c.post("/api/logout", headers={"X-CSRF-Token": r.get_json()["csrfToken"]})
    check("logout -> 200", r.status_code == 200, r.status_code)
    check("session dropped after logout",
          c.get("/api/admin/ping").status_code == 401)
    server._failed_logins.clear()


def test_rate_limit():
    server._failed_logins.clear()
    c = anon_client()
    token = c.get("/api/session").get_json()["csrfToken"]
    codes = []
    for _ in range(6):
        codes.append(
            c.post("/api/login",
                   json={"email": "info@rokoshots.hu", "password": "wrong"},
                   headers={"X-CSRF-Token": token}).status_code
        )
    check("5 failures allowed then 429", codes == [401] * 5 + [429], codes)

    r = c.post("/api/login", json={"email": "info@rokoshots.hu", "password": PASSWORD},
               headers={"X-CSRF-Token": token})
    check("correct password blocked while locked out", r.status_code == 429, r.status_code)
    check("Retry-After sent", r.headers.get("Retry-After") is not None)
    server._failed_logins.clear()


# ===================================================================== #
# Clients — read access
# ===================================================================== #
def test_list_is_public():
    reset_db()
    admin, token = logged_in_client()
    admin.post("/api/clients", json={"name": "Public Co"},
               headers={"X-CSRF-Token": token})

    r = anon_client().get("/api/clients")
    check("GET /api/clients is public", r.status_code == 200, r.status_code)
    check("anonymous sees the client", names_of(anon_client()) == ["Public Co"])


def test_public_payload_shape():
    """The contract clients.js renders from."""
    reset_db()
    admin, token = logged_in_client()
    h = {"X-CSRF-Token": token}
    admin.post("/api/clients",
               json={"name": "With Everything", "logo": "l.svg",
                     "photos": ["p1.jpg", "p2.jpg"]}, headers=h)
    # No logo, no photos — the row still has to render on the public page.
    admin.post("/api/clients", json={"name": "Bare Minimum"}, headers=h)

    rows = anon_client().get("/api/clients").get_json()["clients"]
    full, bare = rows[0], rows[1]

    for key in ("id", "name", "slug", "logo", "position", "photos"):
        check(f"payload exposes '{key}'", key in full, sorted(full))

    check("photos is a list of plain filenames",
          full["photos"] == ["p1.jpg", "p2.jpg"], full["photos"])
    check("photoless client gets an empty list",
          bare["photos"] == [], bare["photos"])
    check("logoless client gets null, not ''",
          bare["logo"] is None, repr(bare["logo"]))
    check("positions are 0-based and ordered",
          [r["position"] for r in rows] == [0, 1], [r["position"] for r in rows])

    # Hostile text must survive the round trip untouched; escaping is the
    # page's job, and it can only do it if the API does not mangle this.
    nasty = 'Quote"And<img src=x onerror=alert(1)>'
    admin.post("/api/clients", json={"name": nasty}, headers=h)
    stored = [c["name"] for c in anon_client().get("/api/clients").get_json()["clients"]]
    check("markup in a name is stored verbatim", nasty in stored, stored[-1])


# ===================================================================== #
# Clients — writes are guarded
# ===================================================================== #
def test_writes_require_login():
    reset_db()
    admin, token = logged_in_client()
    admin.post("/api/clients", json={"name": "Guarded"},
               headers={"X-CSRF-Token": token})
    cid = anon_client().get("/api/clients").get_json()["clients"][0]["id"]

    anon = anon_client()
    anon.get("/api/session")  # gets a CSRF token, but no session
    cases = [
        ("POST /api/clients", anon.post("/api/clients", json={"name": "X"})),
        ("PUT /api/clients/<id>", anon.put(f"/api/clients/{cid}", json={"name": "X"})),
        ("DELETE /api/clients/<id>", anon.delete(f"/api/clients/{cid}")),
        ("POST /api/clients/reorder", anon.post("/api/clients/reorder",
                                                json={"order": [cid]})),
    ]
    for label, res in cases:
        check(f"{label} without login -> 401", res.status_code == 401, res.status_code)

    check("client survived the unauthorised calls", names_of(anon_client()) == ["Guarded"])


def test_writes_require_csrf():
    reset_db()
    admin, token = logged_in_client()
    admin.post("/api/clients", json={"name": "CsrfTarget"},
               headers={"X-CSRF-Token": token})
    cid = anon_client().get("/api/clients").get_json()["clients"][0]["id"]

    bad = {"X-CSRF-Token": "not-the-right-token"}
    cases = [
        ("POST /api/clients", admin.post("/api/clients", json={"name": "X"})),
        ("POST with wrong CSRF", admin.post("/api/clients", json={"name": "X"},
                                            headers=bad)),
        ("PUT", admin.put(f"/api/clients/{cid}", json={"name": "X"}, headers=bad)),
        ("DELETE", admin.delete(f"/api/clients/{cid}", headers=bad)),
        ("reorder", admin.post("/api/clients/reorder", json={"order": [cid]},
                               headers=bad)),
    ]
    for label, res in cases:
        check(f"{label} without valid CSRF -> 403", res.status_code == 403, res.status_code)

    check("client survived the CSRF-less calls", names_of(anon_client()) == ["CsrfTarget"])


# ===================================================================== #
# Clients — CRUD
# ===================================================================== #
def test_create_and_validation():
    reset_db()
    admin, token = logged_in_client()
    h = {"X-CSRF-Token": token}

    r = admin.post("/api/clients",
                   json={"name": "Hotel Zed", "logo": "z.svg",
                         "photos": ["a.jpg", "b.jpg"]}, headers=h)
    check("create -> 201", r.status_code == 201, r.status_code)
    created = r.get_json()["client"]
    check("create returns photos in order", created["photos"] == ["a.jpg", "b.jpg"])
    check("create assigns a slug", created["slug"] == "hotel-zed", created["slug"])

    check("empty name rejected",
          admin.post("/api/clients", json={"name": "  "}, headers=h).status_code == 400)
    check("over-long name rejected",
          admin.post("/api/clients", json={"name": "x" * 200},
                     headers=h).status_code == 400)
    check("path in filename rejected",
          admin.post("/api/clients",
                     json={"name": "Bad", "photos": ["../../etc/passwd"]},
                     headers=h).status_code == 400)
    check("non-list photos rejected",
          admin.post("/api/clients", json={"name": "Bad2", "photos": "a.jpg"},
                     headers=h).status_code == 400)
    check("duplicate names get distinct slugs",
          admin.post("/api/clients", json={"name": "Hotel Zed"},
                     headers=h).get_json()["client"]["slug"] == "hotel-zed-2")


def test_update():
    reset_db()
    admin, token = logged_in_client()
    h = {"X-CSRF-Token": token}
    cid = admin.post("/api/clients",
                     json={"name": "Before", "logo": "old.svg",
                           "photos": ["1.jpg", "2.jpg"]},
                     headers=h).get_json()["client"]["id"]

    r = admin.put(f"/api/clients/{cid}", json={"name": "After"}, headers=h)
    check("update name -> 200", r.status_code == 200, r.status_code)
    check("name changed", r.get_json()["client"]["name"] == "After")
    check("partial update keeps photos",
          r.get_json()["client"]["photos"] == ["1.jpg", "2.jpg"])
    check("partial update keeps logo", r.get_json()["client"]["logo"] == "old.svg")

    r = admin.put(f"/api/clients/{cid}", json={"photos": ["2.jpg", "1.jpg"]}, headers=h)
    check("photo reorder persists", r.get_json()["client"]["photos"] == ["2.jpg", "1.jpg"])

    r = admin.put(f"/api/clients/{cid}", json={"logo": None}, headers=h)
    check("logo can be cleared", r.get_json()["client"]["logo"] is None)

    check("update missing client -> 404",
          admin.put("/api/clients/999999", json={"name": "Ghost"},
                    headers=h).status_code == 404)


def test_delete():
    reset_db()
    admin, token = logged_in_client()
    h = {"X-CSRF-Token": token}
    ids = [admin.post("/api/clients", json={"name": n}, headers=h)
           .get_json()["client"]["id"] for n in ("A", "B", "C")]

    r = admin.delete(f"/api/clients/{ids[1]}", headers=h)
    check("delete -> 200", r.status_code == 200, r.status_code)
    check("client removed", names_of(anon_client()) == ["A", "C"])

    positions = [c["position"] for c in anon_client().get("/api/clients").get_json()["clients"]]
    check("positions stay contiguous after delete", positions == [0, 1], positions)
    check("deleting twice -> 404",
          admin.delete(f"/api/clients/{ids[1]}", headers=h).status_code == 404)

    # Cascade: the orphaned photo rows must be gone too.
    conn = server.get_db()
    leftover = conn.execute(
        "SELECT COUNT(*) AS n FROM client_photos WHERE client_id = ?", (ids[1],)
    ).fetchone()["n"]
    conn.close()
    check("photos cascade on delete", leftover == 0, leftover)


def test_ordering():
    reset_db()
    admin, token = logged_in_client()
    h = {"X-CSRF-Token": token}
    ids = {n: admin.post("/api/clients", json={"name": n}, headers=h)
           .get_json()["client"]["id"] for n in ("A", "B", "C")}
    check("created in order", names_of(anon_client()) == ["A", "B", "C"])

    r = admin.post("/api/clients/reorder",
                   json={"order": [ids["C"], ids["A"], ids["B"]]}, headers=h)
    check("reorder -> 200", r.status_code == 200, r.status_code)
    check("order applied", names_of(anon_client()) == ["C", "A", "B"])
    check("reorder persists for anonymous readers",
          [c["position"] for c in anon_client().get("/api/clients").get_json()["clients"]]
          == [0, 1, 2])

    check("partial order rejected",
          admin.post("/api/clients/reorder", json={"order": [ids["A"]]},
                     headers=h).status_code == 400)
    check("duplicate ids rejected",
          admin.post("/api/clients/reorder",
                     json={"order": [ids["A"], ids["A"], ids["B"]]},
                     headers=h).status_code == 400)
    check("unknown id rejected",
          admin.post("/api/clients/reorder",
                     json={"order": [ids["A"], ids["B"], 999999]},
                     headers=h).status_code == 400)
    check("order unchanged after rejected reorders",
          names_of(anon_client()) == ["C", "A", "B"])

    # Insert at an explicit slot.
    admin.post("/api/clients", json={"name": "Z", "position": 0}, headers=h)
    check("create at position 0 goes first", names_of(anon_client())[0] == "Z")

    # Move via PUT position.
    admin.put(f"/api/clients/{ids['B']}", json={"position": 0}, headers=h)
    check("update position moves the client", names_of(anon_client())[0] == "B")


# ===================================================================== #
# Seed import
# ===================================================================== #
def test_import_is_idempotent():
    reset_db()
    conn = server.get_db()
    with conn:
        inserted, updated, skipped = import_clients(conn)
    check("first import inserts 20", len(inserted) == 20, len(inserted))
    check("first import skips none", skipped == [], skipped)

    after_first = names_of(anon_client())
    expected = [name for name, _, _ in seed_clients()]
    check("import preserves clients.js order", after_first == expected, after_first[:3])

    photos = anon_client().get("/api/clients").get_json()["clients"]
    check("Starbucks photos imported",
          photos[0]["photos"] == ["star1.jpg", "star2.jpg", "star3.jpg", "star4.jpg"],
          photos[0]["photos"])
    check("Simon's burger has its single photo",
          photos[10]["photos"] == ["simons.PNG"], photos[10]["photos"])
    check("logo imported for Starbucks", photos[0]["logo"] == "starbucks-logo.svg")
    total_photos = sum(len(c["photos"]) for c in photos)
    check("all 82 photos imported", total_photos == 82, total_photos)

    # Second run must be a no-op.
    with conn:
        inserted2, updated2, skipped2 = import_clients(conn)
    check("second import inserts nothing", inserted2 == [], inserted2)
    check("second import skips all 20", len(skipped2) == 20, len(skipped2))
    check("still exactly 20 clients", len(names_of(anon_client())) == 20)
    check("order unchanged by second run", names_of(anon_client()) == expected)

    # A third run must not disturb manual edits either.
    admin, token = logged_in_client()
    first_id = anon_client().get("/api/clients").get_json()["clients"][0]["id"]
    admin.put(f"/api/clients/{first_id}", json={"name": "Starbucks Budapest"},
              headers={"X-CSRF-Token": token})
    with conn:
        inserted3, _, _ = import_clients(conn)
    check("renamed client is not re-inserted", inserted3 == [], inserted3)
    check("still 20 after renaming and re-importing",
          len(names_of(anon_client())) == 20, len(names_of(anon_client())))
    check("the rename survives re-import",
          "Starbucks Budapest" in names_of(anon_client()))

    # A dashboard-created client must never be mistaken for a seed entry.
    admin.post("/api/clients", json={"name": "Brand New Cafe"},
               headers={"X-CSRF-Token": token})
    with conn:
        inserted4, _, skipped4 = import_clients(conn)
    check("manual client does not confuse the import", inserted4 == [], inserted4)
    check("import still recognises all 20 seeds", len(skipped4) == 20, len(skipped4))
    check("manual client survives import",
          "Brand New Cafe" in names_of(anon_client()))
    check("21 clients after one manual addition",
          len(names_of(anon_client())) == 21, len(names_of(anon_client())))
    conn.close()


def test_import_update_flag():
    reset_db()
    conn = server.get_db()
    with conn:
        import_clients(conn)
    admin, token = logged_in_client()
    cid = anon_client().get("/api/clients").get_json()["clients"][0]["id"]
    admin.put(f"/api/clients/{cid}", json={"photos": ["replaced.jpg"]},
              headers={"X-CSRF-Token": token})

    with conn:
        _, updated, _ = import_clients(conn, update_existing=True)
    check("--update refreshes all 20", len(updated) == 20, len(updated))
    restored = anon_client().get("/api/clients").get_json()["clients"][0]["photos"]
    check("--update restores clients.js photos",
          restored == ["star1.jpg", "star2.jpg", "star3.jpg", "star4.jpg"], restored)
    conn.close()


# ===================================================================== #
# Uploads
# ===================================================================== #
def make_image(fmt="JPEG", size=(2400, 1600), colour=(180, 90, 40), mode="RGB", **save):
    im = Image.new(mode, size, colour)
    buf = io.BytesIO()
    im.save(buf, fmt, **save)
    return buf.getvalue()


def exif_jpeg(size=(120, 60)):
    """A JPEG carrying orientation=6 (rotate 90) plus GPS and camera tags."""
    im = Image.new("RGB", size, (20, 140, 90))
    exif = Image.Exif()
    exif[0x0112] = 6                      # Orientation
    exif[0x010F] = "ACME Cameras"         # Make
    exif[0x0110] = "SuperShot 9000"       # Model
    gps = exif.get_ifd(0x8825)
    gps[1] = "N"
    gps[2] = (47.0, 29.0, 54.0)           # Budapest-ish
    gps[3] = "E"
    gps[4] = (19.0, 2.0, 26.0)
    buf = io.BytesIO()
    im.save(buf, "JPEG", exif=exif)
    return buf.getvalue()


def post_upload(client, token, data, filename="photo.jpg", route="photo"):
    return client.post(
        f"/api/uploads/{route}",
        data={"file": (io.BytesIO(data), filename)},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": token},
    )


def upload_paths(filename):
    return (server.UPLOAD_FULL / filename, server.UPLOAD_THUMB / filename)


def test_upload_requires_auth_and_csrf():
    anon = anon_client()
    anon.get("/api/session")
    r = post_upload(anon, "whatever", make_image())
    check("photo upload without login -> 401", r.status_code == 401, r.status_code)
    r = post_upload(anon, "whatever", make_image(), route="logo")
    check("logo upload without login -> 401", r.status_code == 401, r.status_code)

    admin, token = logged_in_client()
    r = post_upload(admin, "wrong-token", make_image())
    check("photo upload with bad CSRF -> 403", r.status_code == 403, r.status_code)
    r = admin.post("/api/uploads/photo",
                   data={"file": (io.BytesIO(make_image()), "a.jpg")},
                   content_type="multipart/form-data")
    check("photo upload with no CSRF -> 403", r.status_code == 403, r.status_code)


def test_upload_produces_matching_derivatives():
    admin, token = logged_in_client()
    r = post_upload(admin, token, make_image(size=(4000, 3000)))
    check("upload -> 201", r.status_code == 201, r.get_json())
    name = r.get_json().get("filename", "")
    check("returns a random .jpg name",
          name.endswith(".jpg") and len(name) == 36, name)

    full_path, thumb_path = upload_paths(name)
    check("full derivative written", full_path.is_file(), full_path)
    check("thumb derivative written", thumb_path.is_file(), thumb_path)

    with Image.open(full_path) as im:
        im.load()
        check("full max edge is 1920", max(im.size) == images.FULL_EDGE, im.size)
        check("full keeps aspect ratio", im.size == (1920, 1440), im.size)
        check("full is RGB", im.mode == "RGB", im.mode)
        check("full is progressive", bool(im.info.get("progressive")))
        full_q = im.quantization
    with Image.open(thumb_path) as im:
        im.load()
        check("thumb max edge is 640", max(im.size) == images.THUMB_EDGE, im.size)
        check("thumb is RGB", im.mode == "RGB", im.mode)
        check("thumb is progressive", bool(im.info.get("progressive")))
        thumb_q = im.quantization

    # Quantization tables must match the images already in optimized/.
    def tables(path):
        with Image.open(path) as im:
            im.load()
            return {k: tuple(v) for k, v in im.quantization.items()}

    ref_full = SERVER_DIR.parent / "optimized" / "full" / "star1.jpg"
    ref_thumb = SERVER_DIR.parent / "optimized" / "thumb" / "star1.jpg"
    if ref_full.is_file():
        check("full quality matches the existing optimized/full images",
              {k: tuple(v) for k, v in full_q.items()} == tables(ref_full))
    if ref_thumb.is_file():
        check("thumb quality matches the existing optimized/thumb images",
              {k: tuple(v) for k, v in thumb_q.items()} == tables(ref_thumb))


def test_upload_filenames_are_random():
    admin, token = logged_in_client()
    payload = make_image(size=(400, 400))
    names = {post_upload(admin, token, payload, "same-name.jpg").get_json()["filename"]
             for _ in range(3)}
    check("identical files get distinct random names", len(names) == 3, names)
    check("original filename is discarded",
          all("same-name" not in n for n in names), names)


def test_exif_rotation_and_metadata_strip():
    admin, token = logged_in_client()
    r = post_upload(admin, token, exif_jpeg(size=(120, 60)))
    check("exif photo accepted", r.status_code == 201, r.get_json())
    name = r.get_json()["filename"]
    full_path, _ = upload_paths(name)

    with Image.open(full_path) as im:
        im.load()
        # Orientation 6 means the stored 120x60 should display as 60x120.
        check("EXIF rotation applied to pixels", im.size == (60, 120), im.size)
        exif = im.getexif()
        check("no EXIF block in output", len(exif) == 0, dict(exif))
        check("no GPS IFD in output", 0x8825 not in exif, dict(exif))
        check("no raw exif bytes in info", im.info.get("exif") is None)
        check("no ICC profile in output", im.info.get("icc_profile") is None)
        raw = full_path.read_bytes()
    check("camera make not present in file bytes", b"ACME Cameras" not in raw)
    check("no EXIF APP1 marker in file bytes", b"Exif\x00\x00" not in raw)


def test_rejects_non_images_and_liars():
    admin, token = logged_in_client()
    svg = b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg">' \
          b'<script>alert(1)</script></svg>'
    cases = [
        ("SVG", svg, "logo.svg"),
        ("SVG renamed to .jpg", svg, "sneaky.jpg"),
        ("SVG renamed to .png", svg, "sneaky.png"),
        ("PDF", b"%PDF-1.4\n%abc\n", "doc.pdf"),
        ("plain text", b"just some text, definitely not an image", "note.jpg"),
        ("GIF", b"GIF89a" + b"\x00" * 40, "anim.gif"),
        ("BMP", b"BM" + b"\x00" * 40, "pic.bmp"),
        ("zip", b"PK\x03\x04" + b"\x00" * 40, "bundle.zip"),
        ("empty file", b"", "empty.jpg"),
        ("truncated JPEG", make_image()[:200], "broken.jpg"),
    ]
    for label, payload, filename in cases:
        r = post_upload(admin, token, payload, filename)
        check(f"rejects {label} -> 400", r.status_code == 400, r.status_code)
        check(f"{label} rejection has a message", bool(r.get_json().get("error")))

    r = post_upload(admin, token, svg, "logo.svg", route="logo")
    check("logo route rejects SVG too", r.status_code == 400, r.status_code)
    check("SVG rejection names SVG specifically",
          "SVG" in r.get_json().get("error", ""), r.get_json())

    before = len(list(server.UPLOAD_FULL.iterdir()))
    post_upload(admin, token, svg, "x.jpg")
    check("rejected upload writes nothing to disk",
          len(list(server.UPLOAD_FULL.iterdir())) == before)


def test_accepts_png_and_webp():
    admin, token = logged_in_client()
    for fmt, filename in (("PNG", "a.png"), ("WEBP", "a.webp")):
        r = post_upload(admin, token, make_image(fmt, size=(800, 600)), filename)
        check(f"{fmt} accepted -> 201", r.status_code == 201, r.get_json())
        name = r.get_json()["filename"]
        check(f"{fmt} converted to .jpg", name.endswith(".jpg"), name)
        with Image.open(upload_paths(name)[0]) as im:
            check(f"{fmt} derivative is RGB", im.mode == "RGB", im.mode)

    # Transparency must land on white, not black.
    rgba = make_image("PNG", size=(300, 300), colour=(255, 0, 0, 0), mode="RGBA")
    r = post_upload(admin, token, rgba, "alpha.png")
    check("transparent PNG accepted", r.status_code == 201, r.get_json())
    with Image.open(upload_paths(r.get_json()["filename"])[0]) as im:
        im.load()
        px = im.convert("RGB").getpixel((150, 150))
        check("transparency flattened to white", all(c > 240 for c in px), px)


def test_size_and_dimension_limits():
    admin, token = logged_in_client()

    # Longest-edge cap. Cheap to build: 16000x8 is only a few hundred KB.
    r = post_upload(admin, token, make_image(size=(16000, 8)), "wide.jpg")
    check("over-long edge rejected -> 400", r.status_code == 400, r.status_code)
    check("edge rejection mentions the limit",
          str(images.MAX_EDGE) in r.get_json().get("error", ""), r.get_json())

    # Megapixel cap, lowered so the test does not allocate 150 MB.
    original = images.MAX_PIXELS
    images.MAX_PIXELS = 100_000
    try:
        r = post_upload(admin, token, make_image(size=(800, 600)), "big.jpg")
        check("over-pixel-budget rejected -> 400", r.status_code == 400, r.status_code)
    finally:
        images.MAX_PIXELS = original

    # Byte cap, likewise lowered rather than generating 40 MB.
    original_bytes = images.MAX_UPLOAD_BYTES
    images.MAX_UPLOAD_BYTES = 2048
    try:
        r = post_upload(admin, token, make_image(size=(900, 900)), "heavy.jpg")
        check("oversized file rejected -> 400", r.status_code == 400, r.status_code)
        check("size rejection mentions MB", "MB" in r.get_json().get("error", ""))
    finally:
        images.MAX_UPLOAD_BYTES = original_bytes

    check("40MB is the configured per-file cap",
          images.MAX_UPLOAD_BYTES == 40 * 1024 * 1024, images.MAX_UPLOAD_BYTES)


def test_json_endpoints_keep_a_small_body_limit():
    admin, token = logged_in_client()
    r = admin.post("/api/clients",
                   data=b'{"name":"' + b"x" * (2 * 1024 * 1024) + b'"}',
                   content_type="application/json",
                   headers={"X-CSRF-Token": token})
    check("2MB JSON body rejected -> 413", r.status_code == 413, r.status_code)


def test_uploads_are_served():
    admin, token = logged_in_client()
    name = post_upload(admin, token, make_image(size=(900, 600))).get_json()["filename"]

    anon = anon_client()
    for kind in ("thumb", "full"):
        r = anon.get(f"/optimized/{kind}/{name}")
        check(f"uploaded {kind} served -> 200", r.status_code == 200, r.status_code)
        check(f"uploaded {kind} is a jpeg",
              r.data[:3] == b"\xff\xd8\xff", r.data[:8])

    check("repo image still served",
          anon.get("/optimized/thumb/star1.jpg").status_code == 200)
    check("unknown asset -> 404",
          anon.get("/optimized/thumb/nope-not-here.jpg").status_code == 404)
    for bad in ("../../server/.env", "..%2f..%2fserver%2f.env", "sub/dir.jpg"):
        check(f"traversal '{bad}' blocked",
              anon.get(f"/optimized/full/{bad}").status_code in (301, 308, 404),
              anon.get(f"/optimized/full/{bad}").status_code)


def test_logo_upload_and_cleanup():
    reset_db()
    admin, token = logged_in_client()
    rgba = make_image("PNG", size=(600, 200), colour=(255, 255, 255, 0), mode="RGBA")
    r = post_upload(admin, token, rgba, "logo.png", route="logo")
    check("logo upload -> 201", r.status_code == 201, r.get_json())
    logo = r.get_json()["logo"]
    check("logo path is under uploads/logos/",
          logo.startswith("uploads/logos/"), logo)

    logo_file = server.UPLOAD_LOGOS / logo.split("/")[-1]
    check("logo file written", logo_file.is_file(), logo_file)
    with Image.open(logo_file) as im:
        im.load()
        check("logo keeps its alpha channel", im.mode == "RGBA", im.mode)
        check("logo capped at 512px", max(im.size) <= images.LOGO_EDGE, im.size)
    check("logo served over HTTP",
          anon_client().get("/" + logo).status_code == 200)

    cid = admin.post("/api/clients", json={"name": "LogoCo", "logo": logo},
                     headers={"X-CSRF-Token": token}).get_json()["client"]["id"]
    admin.put(f"/api/clients/{cid}", json={"logo": None},
              headers={"X-CSRF-Token": token})
    check("clearing the logo deletes its file", not logo_file.is_file())

    # A bogus logo path must not be accepted at all.
    for bad in ("../../../etc/passwd", "uploads/logos/../../app.py", "/etc/passwd"):
        rr = admin.post("/api/clients", json={"name": "Bad", "logo": bad},
                        headers={"X-CSRF-Token": token})
        check(f"logo path '{bad}' rejected", rr.status_code == 400, rr.status_code)


def test_deletes_only_uploaded_files():
    reset_db()
    admin, token = logged_in_client()
    h = {"X-CSRF-Token": token}

    name = post_upload(admin, token, make_image(size=(700, 500))).get_json()["filename"]
    full_path, thumb_path = upload_paths(name)

    repo_thumb = SERVER_DIR.parent / "optimized" / "thumb" / "star1.jpg"
    repo_full = SERVER_DIR.parent / "optimized" / "full" / "star1.jpg"
    repo_existed = repo_thumb.is_file() and repo_full.is_file()

    # One uploaded photo next to a repo image on the same client.
    cid = admin.post("/api/clients",
                     json={"name": "Mixed", "photos": [name, "star1.jpg"]},
                     headers=h).get_json()["client"]["id"]

    conn = server.get_db()
    flags = {r["filename"]: r["uploaded"] for r in conn.execute(
        "SELECT filename, uploaded FROM client_photos WHERE client_id = ?", (cid,))}
    conn.close()
    check("uploaded photo flagged uploaded=1", flags.get(name) == 1, flags)
    check("repo photo flagged uploaded=0", flags.get("star1.jpg") == 0, flags)

    # Drop the uploaded one from the list -> its files go.
    admin.put(f"/api/clients/{cid}", json={"photos": ["star1.jpg"]}, headers=h)
    check("removing an uploaded photo deletes its full copy", not full_path.is_file())
    check("removing an uploaded photo deletes its thumb", not thumb_path.is_file())
    if repo_existed:
        check("repo thumb untouched after photo removal", repo_thumb.is_file())
        check("repo full untouched after photo removal", repo_full.is_file())

    # Now delete a client holding both kinds.
    name2 = post_upload(admin, token, make_image(size=(700, 500))).get_json()["filename"]
    full2, thumb2 = upload_paths(name2)
    cid2 = admin.post("/api/clients",
                      json={"name": "Doomed", "photos": [name2, "star2.jpg"]},
                      headers=h).get_json()["client"]["id"]
    admin.delete(f"/api/clients/{cid2}", headers=h)
    check("deleting a client removes its uploaded full", not full2.is_file())
    check("deleting a client removes its uploaded thumb", not thumb2.is_file())
    if repo_existed:
        check("repo images survive client deletion",
              repo_thumb.is_file() and repo_full.is_file()
              and (SERVER_DIR.parent / "optimized" / "thumb" / "star2.jpg").is_file())

    # A filename shared by two clients must not be deleted while still in use.
    shared = post_upload(admin, token, make_image(size=(500, 500))).get_json()["filename"]
    shared_full, _ = upload_paths(shared)
    a = admin.post("/api/clients", json={"name": "ShareA", "photos": [shared]},
                   headers=h).get_json()["client"]["id"]
    admin.post("/api/clients", json={"name": "ShareB", "photos": [shared]}, headers=h)
    admin.delete(f"/api/clients/{a}", headers=h)
    check("file still referenced by another client is kept", shared_full.is_file())


def test_upload_before_the_client_exists():
    """Photos and a logo must be uploadable while composing a new client.

    The dashboard has no client id to attach them to until the first save,
    so the upload routes must not depend on one; the filenames are carried
    in the draft and submitted with the creating POST.
    """
    reset_db()
    admin, token = logged_in_client()
    h = {"X-CSRF-Token": token}

    check("no clients exist yet",
          anon_client().get("/api/clients").get_json()["clients"] == [])

    # Upload with an empty database — nothing to reference, and that is fine.
    first = post_upload(admin, token, make_image(size=(2200, 1500)), "new-a.jpg")
    second = post_upload(admin, token, make_image(size=(1400, 2000)), "new-b.jpg")
    check("photo upload works with no client -> 201",
          first.status_code == 201 and second.status_code == 201,
          (first.status_code, second.status_code))

    logo_res = post_upload(
        admin, token,
        make_image("PNG", size=(700, 250), colour=(120, 200, 230, 0), mode="RGBA"),
        "brand.png", route="logo",
    )
    check("logo upload works with no client -> 201",
          logo_res.status_code == 201, logo_res.status_code)

    names = [first.get_json()["filename"], second.get_json()["filename"]]
    logo = logo_res.get_json()["logo"]

    # Files are on disk and servable before any client references them.
    for name in names:
        full, thumb = upload_paths(name)
        check(f"{name[:8]}… stored before save", full.is_file() and thumb.is_file())
    check("uploads are servable pre-save",
          anon_client().get(f"/optimized/thumb/{names[0]}").status_code == 200)
    check("logo is servable pre-save",
          anon_client().get("/" + logo).status_code == 200)

    # First save: the creating POST carries the already-uploaded filenames.
    created = admin.post("/api/clients",
                         json={"name": "Brand New Venue", "logo": logo,
                               "photos": names, "position": 0},
                         headers=h)
    check("create with pre-uploaded files -> 201", created.status_code == 201,
          created.get_json())
    client = created.get_json()["client"]
    check("photo order preserved through creation", client["photos"] == names,
          client["photos"])
    check("logo preserved through creation", client["logo"] == logo, client["logo"])
    check("new client landed at position 0", client["position"] == 0)

    conn = server.get_db()
    flags = {r["filename"]: r["uploaded"] for r in conn.execute(
        "SELECT filename, uploaded FROM client_photos WHERE client_id = ?",
        (client["id"],))}
    conn.close()
    check("pre-save uploads are owned by us (uploaded=1)",
          all(flags.get(n) == 1 for n in names), flags)

    # And the whole lot is reclaimed when the brand-new client is deleted.
    admin.delete(f"/api/clients/{client['id']}", headers=h)
    for name in names:
        full, thumb = upload_paths(name)
        check(f"{name[:8]}… reclaimed on delete",
              not full.is_file() and not thumb.is_file())
    check("logo reclaimed on delete",
          not (server.UPLOAD_LOGOS / logo.split("/")[-1]).is_file())

    repo_thumb = SERVER_DIR.parent / "optimized" / "thumb" / "star1.jpg"
    if repo_thumb.is_file():
        check("repo images untouched by the new-client round trip",
              repo_thumb.is_file())


def test_upload_rejections_before_save_do_not_block_the_batch():
    """A bad file among good ones must not lose the good ones."""
    reset_db()
    admin, token = logged_in_client()
    svg = b'<?xml version="1.0"?><svg xmlns="http://www.w3.org/2000/svg"/>'

    good = post_upload(admin, token, make_image(size=(900, 700)), "ok.jpg")
    bad = post_upload(admin, token, svg, "disguised.jpg")
    good2 = post_upload(admin, token, make_image(size=(800, 800)), "ok2.jpg")

    check("good file before a bad one still succeeds", good.status_code == 201)
    check("bad file rejected on content, not extension", bad.status_code == 400)
    check("good file after a bad one still succeeds", good2.status_code == 201)

    names = [good.get_json()["filename"], good2.get_json()["filename"]]
    check("both good uploads survive on disk",
          all(upload_paths(n)[0].is_file() for n in names))

    created = admin.post("/api/clients",
                         json={"name": "Partial Batch", "photos": names},
                         headers={"X-CSRF-Token": token})
    check("client creates with just the good files",
          created.status_code == 201 and created.get_json()["client"]["photos"] == names,
          created.get_json())


def test_is_managed_upload_guard():
    """The predicate every delete path depends on."""
    name = images.random_name(".jpg")
    (server.UPLOAD_FULL / name).write_bytes(b"x")
    try:
        check("recognises a real upload", server.is_managed_upload(name) is True)
    finally:
        (server.UPLOAD_FULL / name).unlink()

    for bad in ("star1.jpg", "../star1.jpg", "../../optimized/thumb/star1.jpg",
                "/etc/passwd", "", ".hidden", "sub/file.jpg", "does-not-exist.jpg"):
        check(f"refuses to manage '{bad}'", server.is_managed_upload(bad) is False)


# ===================================================================== #
# Static file exposure
# ===================================================================== #
def test_static_guards():
    c = anon_client()
    for path, expected in [
        ("/server/.env", 404),
        ("/server/app.py", 404),
        ("/server/bookings.db", 404),
        ("/server/seed_clients.py", 404),
        ("/.git/config", 404),
        ("/admin.html", 200),
        ("/clients.js", 200),
        ("/", 200),
    ]:
        check(f"GET {path} -> {expected}",
              c.get(path).status_code == expected, c.get(path).status_code)


# ===================================================================== #
def main():
    tests = [
        test_auth, test_rate_limit,
        test_list_is_public, test_public_payload_shape,
        test_writes_require_login, test_writes_require_csrf,
        test_create_and_validation, test_update, test_delete, test_ordering,
        test_import_is_idempotent, test_import_update_flag,
        test_upload_requires_auth_and_csrf, test_upload_produces_matching_derivatives,
        test_upload_filenames_are_random, test_exif_rotation_and_metadata_strip,
        test_rejects_non_images_and_liars, test_accepts_png_and_webp,
        test_size_and_dimension_limits, test_json_endpoints_keep_a_small_body_limit,
        test_uploads_are_served, test_logo_upload_and_cleanup,
        test_deletes_only_uploaded_files,
        test_upload_before_the_client_exists,
        test_upload_rejections_before_save_do_not_block_the_batch,
        test_is_managed_upload_guard,
        test_static_guards,
    ]
    for fn in tests:
        try:
            fn()
        except Exception as exc:  # a crash is a failure, not a stack trace
            check(f"{fn.__name__} raised {type(exc).__name__}", False, exc)

    print()
    passed = sum(1 for _, ok, _ in RESULTS if ok)
    for name, ok, detail in RESULTS:
        line = "  [%s] %s" % ("PASS" if ok else "FAIL", name)
        if not ok and detail:
            line += "   <- %s" % detail
        print(line)
    print("\n%d/%d passed\n" % (passed, len(RESULTS)))
    return 0 if passed == len(RESULTS) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        os.unlink(_tmp_db.name)
        shutil.rmtree(_tmp_uploads, ignore_errors=True)
