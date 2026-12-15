"""
The host's last resort: when scripts/healthcheck.sh can't hand its report to
the app at all (the worker or the database is down), it runs this in a fresh
container from the worker image and pipes:

  {"subs": [<the admins' push addresses, kept from the last good run>], "text": "..."}

It needs no database: the addresses come from stdin and the VAPID key from
the environment. Prints how many devices took it.

  docker compose run --rm --no-deps -T worker python -m app.ops.fallback_push < notice.json
"""

import json
import sys
from types import SimpleNamespace

from app.services import push


def main() -> int:
    data = json.load(sys.stdin)
    if not push.enabled():
        print(0)
        return 1
    body = push.payload(str(data.get("text", "")), {"type": "admin", "section": "issues"}, tag="admin-fallback")
    sent = sum(
        1
        for s in data.get("subs", [])
        if push._send_one(SimpleNamespace(endpoint=s["endpoint"], p256dh=s["p256dh"], auth=s["auth"]), body) is None
    )
    print(sent)
    return 0 if sent else 1


if __name__ == "__main__":
    sys.exit(main())
