#!/usr/bin/env python3
"""Tests for the RokoShots API.

    server/venv/bin/python server/test_app.py

Dependency-free on purpose — plain asserts and a tiny harness, so the
server keeps its three-package requirements list. Runs against a
throwaway SQLite file and injected credentials; your real server/.env
and bookings.db are never touched.
"""

import os
import sys
import tempfile
from pathlib import Path

SERVER_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(SERVER_DIR))

# Must be set before app is imported: it reads these at module scope.
_tmp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
_tmp_db.close()
os.environ["ROKOSHOTS_DB"] = _tmp_db.name
os.environ["SECRET_KEY"] = "test-key-never-used-in-production"
os.environ["ADMIN_EMAIL"] = "info@rokoshots.hu"
os.environ["TRUST_PROXY"] = "0"

from werkzeug.security import generate_password_hash  # noqa: E402

PASSWORD = "CorrectHorse123"
os.environ["ADMIN_PASSWORD_HASH"] = generate_password_hash(PASSWORD, method="scrypt")

sys.argv = ["test_app.py", "--dev"]  # keeps the cookie usable over http

import app as server  # noqa: E402
from import_clients import import_clients  # noqa: E402
from seed_clients import seed_clients  # noqa: E402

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
