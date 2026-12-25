"""Register the hybrid Cloud + Local pipe in Open WebUI's function table.

Runs inside the open-webui container:
    python /tmp/register_hybrid_pipe.py /tmp/hybrid_cloud_local_pipe.py
"""

import json
import os
import sqlite3
import sys
import time

FID = "hybrid_cloud_local"
DB = "/app/backend/data/webui.db"


def manifest_from(content):
    manifest = {}
    lines = content.splitlines()
    if lines and lines[0].strip() == '"""':
        for line in lines[1:]:
            if line.strip() == '"""':
                break
            if ":" in line:
                key, value = line.split(":", 1)
                manifest[key.strip()] = value.strip()
    manifest.setdefault("title", "Гибрид: Облако + Локальная")
    return manifest


def main():
    src = sys.argv[1] if len(sys.argv) > 1 else "/tmp/hybrid_cloud_local_pipe.py"
    if not os.path.isfile(src):
        print("skip: pipe file not found")
        return 0
    if not os.path.isfile(DB):
        print("skip: webui.db not created yet")
        return 0

    content = open(src, encoding="utf-8-sig").read().replace("\r\n", "\n")
    manifest = manifest_from(content)
    meta = json.dumps(
        {"description": manifest.get("description", ""), "manifest": manifest},
        ensure_ascii=False,
    )
    now = int(time.time())

    con = sqlite3.connect(DB, timeout=30)
    try:
        cur = con.cursor()
        tables = {r[0] for r in cur.execute("select name from sqlite_master where type='table'")}
        if "function" not in tables:
            print("skip: function table not created yet")
            return 0

        row = cur.execute(
            "select content, type, is_active, is_global, name from function where id=?", (FID,)
        ).fetchone()
        if row is None:
            uid = None
            if "user" in tables:
                admin = cur.execute(
                    "select id from user where role='admin' order by created_at limit 1"
                ).fetchone()
                if admin:
                    uid = admin[0]
            if uid is None:
                print("skip: no admin account yet")
                return 0
            cur.execute(
                "insert into function (id, user_id, name, type, content, meta, valves, is_active, is_global, updated_at, created_at, version_id) "
                "values (?, ?, ?, 'pipe', ?, ?, NULL, 1, 1, ?, ?, NULL)",
                (FID, uid, manifest["title"], content, meta, now, now),
            )
            con.commit()
            print("inserted")
            return 0

        old_content, old_type, old_active, old_global, old_name = row
        same = (
            (old_content or "").replace("\r\n", "\n") == content
            and old_type == "pipe"
            and bool(old_active)
            and bool(old_global)
            and old_name == manifest["title"]
        )
        if same:
            print("unchanged")
            return 0
        # Keep saved valves (cloud key and model) when the code is updated.
        cur.execute(
            "update function set name=?, type='pipe', content=?, meta=?, is_active=1, is_global=1, updated_at=? where id=?",
            (manifest["title"], content, meta, now, FID),
        )
        con.commit()
        print("updated")
        return 0
    finally:
        con.close()


if __name__ == "__main__":
    sys.exit(main())
