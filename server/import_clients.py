#!/usr/bin/env python3
"""Seed the clients table from the roster hardcoded in clients.js.

    server/venv/bin/python server/import_clients.py

Safe to run repeatedly. Each client is matched on its slug, so a second
run inserts nothing and reports every client as "exists". Clients added
through the dashboard are never touched.

    --update   also refresh the logo and photo list of clients that are
               already present, back to what clients.js says
    --dry-run  report what would happen, change nothing
"""

import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from app import get_db, replace_photos, renumber, slugify, unique_slug  # noqa: E402
from seed_clients import seed_clients  # noqa: E402


def import_clients(conn, update_existing=False):
    """Returns (inserted, updated, skipped) names.

    Identity is `seed_key`, not the name or the slug, so renaming an
    imported client in the dashboard does not cause a later run to
    re-insert it.
    """
    inserted, updated, skipped = [], [], []
    now = datetime.now(timezone.utc).isoformat()

    existing = {
        row["seed_key"]: row["id"]
        for row in conn.execute(
            "SELECT id, seed_key FROM clients WHERE seed_key IS NOT NULL"
        )
    }
    # Adopt rows that match by slug but predate seed_key, so an import run
    # from an earlier build is not duplicated.
    for row in conn.execute(
        "SELECT id, slug FROM clients WHERE seed_key IS NULL"
    ).fetchall():
        key = row["slug"]
        if key in {slugify(n) for n, _, _ in seed_clients()} and key not in existing:
            conn.execute(
                "UPDATE clients SET seed_key = ? WHERE id = ?", (key, row["id"])
            )
            existing[key] = row["id"]

    next_position = conn.execute(
        "SELECT COALESCE(MAX(position) + 1, 0) AS n FROM clients"
    ).fetchone()["n"]

    for name, logo, photos in seed_clients():
        seed_key = slugify(name)
        client_id = existing.get(seed_key)

        if client_id is not None:
            if update_existing:
                conn.execute(
                    "UPDATE clients SET name = ?, logo = ?, updated_at = ? WHERE id = ?",
                    (name, logo, now, client_id),
                )
                replace_photos(conn, client_id, photos)
                updated.append(name)
            else:
                skipped.append(name)
            continue

        cur = conn.execute(
            "INSERT INTO clients"
            " (name, slug, seed_key, logo, position, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (name, unique_slug(conn, name), seed_key, logo, next_position, now, now),
        )
        replace_photos(conn, cur.lastrowid, photos)
        existing[seed_key] = cur.lastrowid
        next_position += 1
        inserted.append(name)

    renumber(conn)
    return inserted, updated, skipped


def main():
    update_existing = "--update" in sys.argv
    dry_run = "--dry-run" in sys.argv

    conn = get_db()
    try:
        before = conn.execute("SELECT COUNT(*) AS n FROM clients").fetchone()["n"]
        if dry_run:
            inserted, updated, skipped = import_clients(conn, update_existing)
            conn.rollback()
        else:
            with conn:
                inserted, updated, skipped = import_clients(conn, update_existing)
        after = conn.execute("SELECT COUNT(*) AS n FROM clients").fetchone()["n"]

        print()
        print("Importing the clients.js roster" + (" (dry run)" if dry_run else ""))
        print("-" * 46)
        print(f"  inserted : {len(inserted)}")
        print(f"  updated  : {len(updated)}")
        print(f"  exists   : {len(skipped)}")
        for name in inserted:
            print(f"    + {name}")
        for name in updated:
            print(f"    ~ {name}")
        print("-" * 46)
        print(f"  clients in database: {before} -> {after}")
        if skipped and not update_existing:
            print("\n  Already-present clients were left alone.")
            print("  Use --update to reset their logo and photos to clients.js.")
        print()
    finally:
        conn.close()


if __name__ == "__main__":
    main()
