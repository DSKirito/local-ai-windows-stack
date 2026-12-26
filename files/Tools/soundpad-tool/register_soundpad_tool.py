"""Register the Soundpad tool server (http://host.docker.internal:8089) in Open WebUI.

Runs inside the open-webui container:
    python /tmp/register_soundpad_tool.py

Adds one OpenAPI tool server connection named "Soundpad" (Bearer key "local", disabled by
default). Existing connections (Windows Build, GitHub, kompas-mcp, ...) are kept.
If the connection already exists, nothing is changed, so a user choice to enable it is preserved.
Supports both config table layouts: key/value rows (newer Open WebUI) and id/data JSON (older).
Prints: inserted | unchanged | skip: <reason>
"""
import json
import sqlite3
import sys
import time

DB = "/app/backend/data/webui.db"
URL = "http://host.docker.internal:8089"
KEY = "tool_server.connections"
ENTRY = {
    "url": URL,
    "path": "openapi.json",
    "type": "openapi",
    "auth_type": "bearer",
    "forward_cookies": False,
    "headers": None,
    "key": "local",
    "config": {"enable": False, "function_name_filter_list": "", "access_grants": []},
    "info": {"id": "soundpad", "name": "Soundpad", "description": "Озвучка текста через Soundpad локальным нейроголосом Silero и управление звуками Soundpad"},
    "spec_type": "url",
    "spec": "",
}


def same_server(conn):
    if not isinstance(conn, dict):
        return False
    url = str(conn.get("url", "")).rstrip("/")
    return url == URL or url.endswith(":8089")


def as_list(value):
    if value is None:
        return []
    if isinstance(value, (str, bytes)):
        value = json.loads(value or "[]")
    return value if isinstance(value, list) else None


def main():
    con = sqlite3.connect(DB, timeout=30)
    try:
        cur = con.cursor()
        tables = {r[0] for r in cur.execute("select name from sqlite_master where type='table'")}
        if "config" not in tables:
            print("skip: config table not created yet")
            return 0
        cols = [r[1] for r in cur.execute("pragma table_info(config)")]

        if "key" in cols and "value" in cols:
            row = cur.execute("select value from config where key=?", (KEY,)).fetchone()
            conns = as_list(json.loads(row[0]) if row and isinstance(row[0], (str, bytes)) else (row[0] if row else None))
            if conns is None:
                print("skip: tool_server.connections is not a list")
                return 0
            if any(same_server(c) for c in conns):
                print("unchanged")
                return 0
            conns.append(ENTRY)
            payload = json.dumps(conns, ensure_ascii=False)
            if row:
                cur.execute("update config set value=?, updated_at=? where key=?", (payload, int(time.time()), KEY))
            else:
                cur.execute("insert into config (key, value, updated_at) values (?, ?, ?)", (KEY, payload, int(time.time())))
            con.commit()
            print("inserted")
            return 0

        if "data" not in cols:
            print("skip: unexpected config schema " + ",".join(cols))
            return 0
        rows = cur.execute("select id, data from config order by id").fetchall()
        if not rows:
            print("skip: config is empty (Open WebUI has not saved its settings yet)")
            return 0
        rid, data = rows[0]
        cfg = json.loads(data) if isinstance(data, (str, bytes)) else data
        if not isinstance(cfg, dict):
            print("skip: config is not an object")
            return 0
        ts = cfg.setdefault("tool_server", {})
        conns = as_list(ts.get("connections"))
        if conns is None:
            print("skip: tool_server.connections is not a list")
            return 0
        if any(same_server(c) for c in conns):
            print("unchanged")
            return 0
        conns.append(ENTRY)
        ts["connections"] = conns
        cur.execute("update config set data=? where id=?", (json.dumps(cfg, ensure_ascii=False), rid))
        con.commit()
        print("inserted")
        return 0
    finally:
        con.close()


if __name__ == "__main__":
    sys.exit(main())
