"""Register the Soundpad voice bot pipe in Open WebUI's function table.

Runs inside the open-webui container:
    python /tmp/register_soundpad_pipe.py /tmp/soundpad_openwebui_pipe.py
"""

import json
import os
import sqlite3
import sys
import time

FID = "soundpad_voice_bot"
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
    manifest.setdefault("title", "Голосовой бот (Discord / VB-Cable / Soundpad)")
    return manifest


def main():
    src = sys.argv[1] if len(sys.argv) > 1 else "/tmp/soundpad_openwebui_pipe.py"
    if not os.path.isfile(src) or not os.path.isfile(DB):
        print("skip: pipe file or webui.db not found")
        return 0
    content = open(src, encoding="utf-8-sig").read().replace("\r\n", "\n")
    manifest = manifest_from(content)
    meta = json.dumps({"description": manifest.get("description", ""), "manifest": manifest}, ensure_ascii=False)
    now = int(time.time())
    con = sqlite3.connect(DB, timeout=30)
    try:
        cur = con.cursor()
        row = cur.execute("select content, type, is_active, is_global, name from function where id=?", (FID,)).fetchone()
        if row is None:
            admin = cur.execute("select id from user where role='admin' order by created_at limit 1").fetchone()
            if not admin:
                print("skip: no admin account yet")
                return 0
            cur.execute(
                "insert into function (id, user_id, name, type, content, meta, valves, is_active, is_global, updated_at, created_at) "
                "values (?, ?, ?, 'pipe', ?, ?, NULL, 1, 1, ?, ?)",
                (FID, admin[0], manifest["title"], content, meta, now, now),
            )
            con.commit()
            print("inserted")
            return 0
        old_content, old_type, old_active, old_global, old_name = row
        if ((old_content or "").replace("\r\n", "\n") == content and old_type == "pipe"
                and bool(old_active) and bool(old_global) and old_name == manifest["title"]):
            print("unchanged")
            return 0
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
