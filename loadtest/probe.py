"""
Looks at the stack from inside, with the application's own settings.

  python probe.py watch <file>          a line a second: queues, connections, keys
  python probe.py state                 one such line, now
  python probe.py run <task> [json args] [--wait]   queue one of the application's tasks
  python probe.py sql "<query>"         rows as JSON
  python probe.py keys                  Redis keys by family, and which never expire
  python probe.py isolated              proof that nothing can leave this network
"""

import json
import re
import socket
import sys
import time
from collections import Counter

from sqlalchemy import text

from app.celery_app import celery_app
from app.db.session import engine
from app.services.sync_lock import _redis


def state(db) -> dict:
    r = _redis()
    by_state = dict(db.execute(text(
        "SELECT coalesce(state, 'background'), count(*) FROM pg_stat_activity WHERE datname = current_database() "
        "AND pid <> pg_backend_pid() GROUP BY 1")).all())
    by_user = dict(db.execute(text(
        "SELECT usename, count(*) FROM pg_stat_activity WHERE datname = current_database() AND pid <> pg_backend_pid() GROUP BY 1")).all())
    db.rollback()
    clients, memory = r.info("clients"), r.info("memory")
    return {"t": time.time(), "queue_sync": r.llen("celery"), "queue_coach": r.llen("coach") + r.llen("chat"), "unacked": r.hlen("unacked"),
            "db": sum(by_state.values()), "db_active": by_state.get("active", 0), "db_waiting": by_state.get("idle in transaction", 0),
            "db_web": by_user.get("web_rw", 0), "redis_clients": clients["connected_clients"], "redis_mb": round(memory["used_memory"] / 2**20, 1),
            "redis_keys": r.dbsize()}


def watch(path: str) -> None:
    with open(path, "a", buffering=1) as out:
        while True:
            try:
                with engine.connect() as db:
                    while True:
                        out.write(json.dumps(state(db)) + "\n")
                        time.sleep(1)
            except Exception as exc:  # Redis or Postgres is stopped on purpose in some runs
                out.write(json.dumps({"t": time.time(), "error": type(exc).__name__}) + "\n")
                time.sleep(1)


def keys() -> dict:
    r, families, forever, largest = _redis(), Counter(), Counter(), {}
    for raw in r.scan_iter(count=1000):
        key = raw.decode()
        family = re.sub(r"[0-9a-f]{8}-[0-9a-f-]{27}|\d+(-\d+)*", "#", key)
        families[family] += 1
        size = r.memory_usage(key) or 0
        largest[family] = largest.get(family, 0) + size
        if r.ttl(key) == -1:
            forever[family] += 1
    return {"families": dict(families.most_common()), "no_expiry": dict(forever), "bytes": largest}


def isolated() -> dict:
    out = {}
    for host in ("connectapi.garmin.com", "sso.garmin.com", "api.anthropic.com", "api.telegram.org", "smtp.gmail.com", "example.com"):
        try:
            out[host] = socket.gethostbyname(host)
        except OSError as exc:
            out[host] = f"no address ({exc})"
    for address in (("1.1.1.1", 443), ("8.8.8.8", 53)):
        try:
            socket.create_connection(address, timeout=3).close()
            out[address[0]] = "REACHABLE"
        except OSError as exc:
            out[address[0]] = f"blocked ({exc})"
    out["default_route"] = any(line.split()[1] == "00000000" for line in open("/proc/net/route").readlines()[1:])
    return out


command, rest = sys.argv[1], sys.argv[2:]
if command == "watch":
    watch(rest[0])
elif command == "state":
    with engine.connect() as db:
        print(json.dumps(state(db)))
elif command == "run":
    wait = "--wait" in rest
    rest = [a for a in rest if a != "--wait"]
    result = celery_app.send_task(f"app.tasks.{rest[0]}", args=json.loads(rest[1]) if len(rest) > 1 else [])
    if wait:
        began = time.time()
        try:
            answer = result.get(timeout=1200)
            print(json.dumps({"ok": True, "seconds": round(time.time() - began, 2), "answer": str(answer)[:300]}))
        except Exception as exc:
            print(json.dumps({"ok": False, "seconds": round(time.time() - began, 2), "error": f"{type(exc).__name__}: {str(exc)[:300]}"}))
elif command == "sql":
    with engine.begin() as db:
        rows = db.execute(text(rest[0]))
        print(json.dumps([dict(r._mapping) for r in rows] if rows.returns_rows else rows.rowcount, default=str))
elif command == "keys":
    print(json.dumps(keys(), ensure_ascii=False))
elif command == "isolated":
    print(json.dumps(isolated()))
else:
    sys.exit(__doc__)
