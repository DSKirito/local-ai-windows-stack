"""Register the Soundpad tool server (http://host.docker.internal:8089) in Open WebUI.

Runs inside the open-webui container:
    python /tmp/register_soundpad_tool.py

Adds one OpenAPI tool server connection named "Soundpad" (Bearer key "local", disabled by
default like KOMPAS-3D MCP). Existing connections (Windows Build, KOMPAS-3D MCP, ...) are kept.
If the connection already exists, nothing is changed, so a user choice to enable it is preserved.
Prints: inserted | unchanged | skip: <reason>
"""
import json
import sqlite3
import sys

DB = "/app/backend/data/webui.db"
URL = "http://host.docker.internal:8089"
ENTRY = {
    "type": "openapi",
    "url": URL,
    "path": "openapi.json",
    "auth_type": "bearer",
    "key": "local",
    "config": {
        "enable": False,
        "access_grants": [{"principal_type": "user", "principal_id": "*", "permission": "read"}],
    },
    "info": {"id": "soundpad", "name": "Soundpad"},
}


def same_server(conn):
    if not isinstance(conn, dict):
        return False
    url = str(conn.get("url", "")).rstrip("/")
    return url == URL or url.endswith(":8089")


def main():
    con = sqlite3.connect(DB, timeout=30)
    try:
        cur = con.cursor()
        tables = {r[0] for r in cur.execute("select name from sqlite_master where type='table'")}
        if "config" not in tables:
            print("skip: config table not created yet")
            return 0
        cols = [r[1] for r in cur.execute("pragma table_info(config)")]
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
        conns = ts.get("connections")
        if conns is None:
            conns = []
        if isinstance(conns, str):
            conns = json.loads(conns or "[]")
        if not isinstance(conns, list):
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
