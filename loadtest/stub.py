"""
The outside world, faked: Garmin, Claude, Telegram.

The application is not changed and does not know. On this stack's internal
network the real host names (connectapi.garmin.com, api.anthropic.com ...)
are aliases of this container, and the containers trust a certificate
authority made for this run. So the requests are the application's own, over
TLS, through its own client libraries.

How it answers is set while it runs, on port 8080:
  POST /control  {"garmin_latency": 0.3, "garmin_mode": "ok", ...}   see DEFAULTS
  POST /reset    forget the counts
  GET  /stats    what was called, by kind and by second
"""

import asyncio
import base64
import json
import random
import ssl
import time
from collections import Counter
from datetime import date, datetime, timedelta

from aiohttp import web

import payloads as p

# Garmin: 0.3 s a request, an assumption (never measured against the real one).
# Claude: 15 s an answer, the middle of the 10-30 s in the application's own notes.
DEFAULTS = {
    "garmin_latency": 0.3, "garmin_mode": "ok",  # ok | 429 | 500 | 401 | hang | data-429 (opening works, reading is refused)
    "garmin_login_mode": "429",                  # what sso.garmin.com does: 429 | hang
    "claude_latency": 15.0, "claude_mode": "ok",  # ok | 429 | 529 | hang
    "telegram_mode": "ok",
    "new_workout": False,                        # every member has just finished a workout
}
config = dict(DEFAULTS)
HANG_SECONDS = 3600

calls: Counter = Counter()        # (service, endpoint) -> requests
statuses: Counter = Counter()     # (service, status) -> answers
per_second: dict[str, Counter] = {"garmin": Counter(), "claude": Counter()}
in_flight: Counter = Counter()
peak: Counter = Counter()

activity_streams = json.dumps(p.activity_streams()).encode()


def reply(body, status: int = 200) -> web.Response:
    if not isinstance(body, bytes):
        body = json.dumps(body).encode()
    return web.Response(body=body, status=status, content_type="application/json")


async def pause(seconds: float) -> None:
    await asyncio.sleep(seconds * random.uniform(0.7, 1.3))


# --- Garmin -------------------------------------------------------------------------


def member(request: web.Request) -> int:
    """The seed puts the member's id inside the made-up token."""
    try:
        claims = request.headers["Authorization"].split(".")[1]
        return int(json.loads(base64.urlsafe_b64decode(claims + "=" * (-len(claims) % 4)))["uid"])
    except (KeyError, IndexError, ValueError):
        return 1


def _activities(request: web.Request, uid: int) -> list:
    today = date.today()
    q = request.query
    if q.get("startDate"):
        listed = p.activities_between(uid, date.fromisoformat(q["startDate"]), date.fromisoformat(q.get("endDate", today.isoformat())))
    else:
        listed = p.activities_between(uid, today - timedelta(days=430), today)
    if config["new_workout"]:
        listed.insert(0, p.activity(uid, today, start=datetime.now() - timedelta(hours=1), id_offset=100_000))
    start, limit = int(q.get("start", 0)), int(q.get("limit", 20))
    return listed[start:start + limit]


def garmin_answer(request: web.Request) -> tuple[str, object]:
    path, uid, q = request.path, member(request), request.query
    last = path.rsplit("/", 1)[-1]

    def day(text: str) -> date:
        return date.fromisoformat(text)

    if path.endswith("/socialProfile"):
        return "profile", {"displayName": f"load-{uid}", "fullName": f"Load {uid}"}
    if path.endswith("/user-settings"):
        return "user-settings", {"userData": {"gender": "MALE", "measurementSystem": "metric"}}
    if path.endswith("/mylastused"):
        fresh = datetime.now() if config["new_workout"] else datetime.now().replace(minute=0, second=0, microsecond=0)
        return "last-upload", {"lastUsedDeviceUploadTime": int(fresh.timestamp() * 1000)}
    if "/usersummary/daily/" in path:
        return "daily-summary", p.as_json("daily_summary", uid, day(q["calendarDate"]))
    if "dailySleepData" in path:
        return "sleep", p.as_json("sleep", uid, day(q["date"]))
    if "/hrv-service/" in path:
        return "hrv", p.as_json("hrv", uid, day(last))
    if "/maxmet/daily/" in path:
        return "max-metrics", p.as_json("max_metrics", uid, day(last))
    if "trainingstatus" in path:
        return "training-status", p.as_json("training_status", uid, day(last))
    if "trainingreadiness" in path:
        return "training-readiness", p.as_json("readiness", uid, day(last))
    if "racepredictions" in path:
        return "race-predictions", p.race_predictions(uid, day(q["fromCalendarDate"]), day(q["toCalendarDate"]))
    if "personalrecord" in path:
        return "personal-records", p.personal_records(uid)
    if path.endswith("/activities/search/activities"):
        return "activities-by-date" if q.get("startDate") else "activities", _activities(request, uid)
    if path.endswith("/details"):
        return "activity-details", activity_streams
    if path.endswith("/splits"):
        return "activity-splits", p.activity_laps()
    if path.endswith("/hrTimeInZones"):
        return "activity-zones", p.activity_zones()
    if path.endswith("/exerciseSets"):
        return "activity-sets", p.exercise_sets()
    if "dailyHeartRate" in path:
        return "day-heart-rate", p.as_json("heart_rates", uid, day(q["date"]))
    if "dailyStress" in path:
        return "day-stress", p.as_json("stress", uid, day(last))
    if "dailySummaryChart" in path:
        return "day-steps", p.as_json("steps", uid, day(q["date"]))
    return f"UNKNOWN {path}", {}


async def garmin(request: web.Request) -> web.Response:
    name, body = garmin_answer(request)
    calls["garmin", name] += 1
    mode = config["garmin_mode"]
    if mode == "hang":
        await asyncio.sleep(HANG_SECONDS)
    await pause(config["garmin_latency"])
    if mode == "data-429":
        mode = "ok" if name in ("profile", "user-settings") else "429"
    if mode != "ok":
        return reply({"message": f"made-up {mode}"}, int(mode))
    return reply(body)


async def garmin_login(request: web.Request) -> web.Response:
    calls["garmin", "login"] += 1
    if config["garmin_login_mode"] == "hang":
        await asyncio.sleep(HANG_SECONDS)
    await pause(config["garmin_latency"])
    return reply({"message": "made-up 429"}, 429)


# --- Claude -------------------------------------------------------------------------

ANSWER = "השבוע הלך טוב: שלוש ריצות, שינה סבירה ועומס מאוזן. מחר כדאי ריצה קלה של 40 דקות בדופק נמוך. " * 5


async def claude(request: web.Request) -> web.Response:
    body = await request.json()
    calls["claude", body.get("model", "?")] += 1
    mode = config["claude_mode"]
    if mode == "hang":
        await asyncio.sleep(HANG_SECONDS)
    if mode == "429":
        return reply({"type": "error", "error": {"type": "rate_limit_error", "message": "made-up"}}, 429)
    if mode == "529":
        return reply({"type": "error", "error": {"type": "overloaded_error", "message": "made-up"}}, 529)
    if body.get("stream"):
        return await claude_writes(request, body)
    await pause(config["claude_latency"])
    return reply({
        "id": "msg_load", "type": "message", "role": "assistant", "model": body.get("model", "?"),
        "content": [{"type": "text", "text": ANSWER}], "stop_reason": "end_turn", "stop_sequence": None,
        "usage": {"input_tokens": 1500, "output_tokens": 350, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 9000},
    })


async def claude_writes(request: web.Request, body: dict) -> web.StreamResponse:
    """The same answer in the same time: a third of it thinking, the rest word by word."""
    answer = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
    await answer.prepare(request)

    async def event(kind: str, **fields) -> None:
        await answer.write(f"event: {kind}\ndata: {json.dumps({'type': kind, **fields})}\n\n".encode())

    usage = {"input_tokens": 1500, "output_tokens": 1, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 9000}
    await event("message_start", message={
        "id": "msg_load", "type": "message", "role": "assistant", "model": body.get("model", "?"), "content": [],
        "stop_reason": None, "stop_sequence": None, "usage": usage})
    await event("content_block_start", index=0, content_block={"type": "text", "text": ""})
    await pause(config["claude_latency"] / 3)
    words = ANSWER.split(" ")
    for i, word in enumerate(words):
        await event("content_block_delta", index=0, delta={"type": "text_delta", "text": word if i == 0 else f" {word}"})
        await asyncio.sleep(config["claude_latency"] * 2 / 3 / len(words))
    await event("content_block_stop", index=0)
    await event("message_delta", delta={"stop_reason": "end_turn", "stop_sequence": None}, usage={"output_tokens": 350})
    await event("message_stop")
    return answer


# --- Telegram -----------------------------------------------------------------------


async def telegram(request: web.Request) -> web.Response:
    method = request.path.rsplit("/", 1)[-1]
    calls["telegram", method] += 1
    if method == "getUpdates":
        await asyncio.sleep(10)
        return reply({"ok": True, "result": []})
    if method == "getMe":
        return reply({"ok": True, "result": {"id": 1, "is_bot": True, "first_name": "load", "username": "load_bot"}})
    if method.startswith("send"):
        return reply({"ok": True, "result": {"message_id": 1, "date": int(time.time()), "chat": {"id": 1, "type": "private"}, "text": "x"}})
    return reply({"ok": True, "result": True})


# --- routing by host name, counting ---------------------------------------------------


async def outside(request: web.Request) -> web.Response:
    host = request.host.split(":")[0]
    if host == "connectapi.garmin.com" and "oauth" not in request.path:
        service, handler = "garmin", garmin
    elif host.endswith("garmin.com"):
        service, handler = "garmin", garmin_login
    elif host == "api.anthropic.com":
        service, handler = "claude", claude
    elif host == "api.telegram.org":
        service, handler = "telegram", telegram
    else:
        calls["unknown", host] += 1
        return reply({}, 404)
    if service in per_second:
        per_second[service][int(time.time())] += 1
    in_flight[service] += 1
    peak[service] = max(peak[service], in_flight[service])
    try:
        response = await handler(request)
        statuses[service, response.status] += 1
        return response
    finally:
        in_flight[service] -= 1


async def control(request: web.Request) -> web.Response:
    wanted = await request.json()
    unknown = set(wanted) - set(DEFAULTS)
    if unknown:
        return reply({"unknown": sorted(unknown)}, 400)
    config.update(wanted)
    return reply(config)


async def reset(request: web.Request) -> web.Response:
    for counter in (calls, statuses, peak, *per_second.values()):
        counter.clear()
    if request.query.get("config"):
        config.update(DEFAULTS)
    return reply({"ok": True})


def busiest(seconds: Counter, window: int) -> int:
    """The most requests in any `window` seconds in a row."""
    stamps = sorted(seconds)
    best = total = left = 0
    for stamp in stamps:
        total += seconds[stamp]
        while stamps[left] <= stamp - window:
            total -= seconds[stamps[left]]
            left += 1
        best = max(best, total)
    return best


async def stats(request: web.Request) -> web.Response:
    grouped: dict = {}
    for (service, name), count in sorted(calls.items()):
        grouped.setdefault(service, {})[name] = count
    return reply({
        "calls": grouped, "statuses": {f"{s} {c}": n for (s, c), n in sorted(statuses.items())},
        "in_flight": dict(in_flight), "peak_in_flight": dict(peak),
        "timeline": {
            service: {
                "total": sum(seconds.values()), "first": min(seconds, default=None), "last": max(seconds, default=None),
                "busiest_second": busiest(seconds, 1), "busiest_minute": busiest(seconds, 60),
            } for service, seconds in per_second.items()
        },
        "config": config,
    })


async def main() -> None:
    world = web.Application(client_max_size=20 * 2**20)
    world.router.add_route("*", "/{tail:.*}", outside)
    desk = web.Application()
    desk.add_routes([web.post("/control", control), web.post("/reset", reset), web.get("/stats", stats)])
    tls = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    tls.load_cert_chain("/run-files/certs/server.pem")
    for app, port, context in ((world, 443, tls), (desk, 8080, None)):
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        await web.TCPSite(runner, "0.0.0.0", port, ssl_context=context, backlog=2048).start()
    await asyncio.Event().wait()


asyncio.run(main())
