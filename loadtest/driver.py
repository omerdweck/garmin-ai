"""
Members, simulated. Runs in its own container and talks to Caddy the way a
browser does. Which screen asks for what comes from frontend/src (App,
AppBar, useSync, useHealthDay and the screens themselves).

  python driver.py ladder --steps 10,25,50,100,200 --warm 10 --hold 40
  python driver.py login  --count 50 [--one-address]
  python driver.py sync   --count 200
  python driver.py chat   --count 50 --limit 900
  python driver.py crowd  --steps 20,40,60
  python driver.py rate   --start 20 --stage 10
  python driver.py light  --users 10 --seconds 120 [--actions]
  python driver.py flood  --users 10 --seconds 40 --parallel 50
  python driver.py connect --count 15 --users 10
  python driver.py soak   --rps 30 --seconds 600

Writes one JSON file (--out) that run.py turns into the report.
"""

import argparse
import asyncio
import json
import random
import re
import time
from collections import Counter

import aiohttp

from summary import by_name, percentile, summarize

SITE = "http://caddy"
# Past Caddy, for the login burst only: Caddy replaces X-Forwarded-For with
# the real peer, so through it every simulated visitor has one address.
DIRECT = "http://webapp:8000"
HEADERS = {"X-Requested-With": "garmin-ai", "Accept-Encoding": "gzip"}
TIMEOUT = aiohttp.ClientTimeout(total=35)

rows: list = []   # (when it was sent, name, status, ms)
waits: list = []  # (when asked, kind, outcome, seconds) - work the page waits for: a sync, an answer, a day
refusals: Counter = Counter()  # what a failed request says to the member
http: aiohttp.ClientSession


async def call(name: str, method: str, path: str, member: dict | None, body=None, base: str = SITE, headers: dict | None = None):
    """(status, parsed body); status 0 when there was no answer."""
    head = dict(HEADERS)
    if member:
        head["Cookie"] = f"ga_access={member['access']}"
    if headers:
        head.update(headers)
    sent, clock = time.time(), time.perf_counter()
    status, data = 0, None
    try:
        async with http.request(method, base + path, json=body, headers=head) as res:
            raw = await res.read()
            status = res.status
            if "json" in res.headers.get("Content-Type", ""):
                data = json.loads(raw)
    except asyncio.CancelledError:  # the step ended first: keep the time it had already waited
        rows.append((sent, name, -1, (time.perf_counter() - clock) * 1000))
        raise
    except (aiohttp.ClientError, asyncio.TimeoutError, json.JSONDecodeError) as exc:
        refusals[f"{name}: no answer ({type(exc).__name__})"] += 1
    rows.append((sent, name, status, (time.perf_counter() - clock) * 1000))
    if status >= 400:
        detail = data.get("detail") if isinstance(data, dict) else None
        refusals[f"{name}: {status} {detail or ''}".strip()] += 1
    return status, data


async def get(member: dict, path: str, name: str | None = None):
    return await call(name or path.split("?")[0], "GET", path, member)


async def wait_for_job(member: dict, job: str, limit: float) -> str:
    """api.ts waitForJob: every 0.9 s, slowing to 2.5 s; a failed poll is simply repeated."""
    until, delay = time.time() + limit, 0.9
    while time.time() < until:
        await asyncio.sleep(delay)
        delay = min(delay + 0.3, 2.5)
        status, data = await get(member, f"/api/chat/job/{job}", "/api/chat/job")
        if status == 200 and data["state"] == "done":
            return "ok" if data["result"].get("ok") else f"told: {data['result'].get('message')}"
    return "gave up waiting"


async def ask_coach(member: dict, limit: float = 300) -> None:
    asked = time.time()
    status, data = await call("/api/chat/send", "POST", "/api/chat/send", member, {"text": "איך נראה העומס שלי השבוע?"})
    outcome = await wait_for_job(member, data["job"], limit) if status == 200 else f"refused {status}"
    waits.append((asked, "answer", outcome, time.time() - asked))


async def press_sync(member: dict, limit: float = 300) -> None:
    asked = time.time()
    _, before = await get(member, "/api/sync-status")
    status, data = await call("/api/sync", "POST", "/api/sync", member, {})
    outcome = data["status"] if status == 200 else f"refused {status}"
    if outcome in ("started", "syncing"):
        outcome = "gave up waiting"
        while time.time() - asked < limit:
            await asyncio.sleep(4)
            status, now = await get(member, "/api/sync-status")
            if status == 200 and not now["syncing"]:
                changed = before and now["last_synced_at"] != before["last_synced_at"]
                outcome = "ok" if changed else "ended without new data"
                break
    waits.append((asked, "sync", outcome, time.time() - asked))


async def health_day(member: dict, offset: int = 0) -> None:
    asked = time.time()
    status, data = await get(member, f"/api/health-day?offset={offset}")
    if status == 200 and "job" in data:
        waits.append((asked, "day", await wait_for_job(member, data["job"], 90), time.time() - asked))


def together(member: dict, *paths: str):
    return asyncio.gather(*(get(member, path) for path in paths))


async def home(m: dict) -> None:
    await asyncio.gather(together(m, "/api/today", "/api/calories", "/api/health-day/latest"), health_day(m))


async def workouts(m: dict) -> None:
    kind = random.choice(["week", "week", "month", "year"])
    await together(m, f"/api/workouts?kind={kind}&offset=0", f"/api/load?kind={kind}&offset=0", "/api/calendar",
                   "/api/schedule?offset=0", "/api/activities?limit=10", "/api/history-status")


async def health(m: dict) -> None:
    kind = random.choice(["week", "week", "month", "year"])
    await asyncio.gather(together(m, f"/api/health-metrics?kind={kind}&offset=0", "/api/history-status"), health_day(m))


async def workout_page(m: dict) -> None:
    await get(m, f"/api/activities/{m['activity']}", "/api/activities/{id}")


async def goals(m: dict) -> None:
    await get(m, "/api/goals")


async def records(m: dict) -> None:
    await get(m, "/api/records")


async def bell(m: dict) -> None:
    await get(m, "/api/notifications?limit=20")


async def chat(m: dict, question: float = 0.25) -> None:
    status, _ = (await together(m, "/api/chat/history", "/api/chat/cards"))[0]
    if random.random() < question:
        await ask_coach(m)
    else:
        for _ in range(2):  # the page looks for news every 4 seconds
            await asyncio.sleep(4)
            await together(m, "/api/chat/history?after=999999999", "/api/chat/cards")


SCREENS = [(home, 30), (workouts, 20), (health, 20), (workout_page, 10), (chat, 10), (goals, 4), (records, 3), (bell, 3)]
assets: list = []


async def open_app(m: dict, first_visit: bool) -> None:
    await call("page", "GET", "/", None)
    if first_visit:
        await asyncio.gather(*(call("page files", "GET", a, None) for a in assets))
    await get(m, "/api/web/me")
    await asyncio.gather(together(m, "/api/notifications/unread", "/api/sync-status", "/api/avatar"), home(m))


async def person(m: dict, spread: float, sync_chance: float = 0.03) -> None:
    """Opens the app and moves between screens, 4-12 seconds on each, until cancelled."""
    await asyncio.sleep(random.uniform(0, spread))
    await open_app(m, first_visit=random.random() < 0.1)
    checked = time.time()
    while True:
        await asyncio.sleep(random.uniform(4, 12))
        screen = random.choices([s for s, _ in SCREENS], [w for _, w in SCREENS])[0]
        await screen(m)
        if random.random() < sync_chance:
            await press_sync(m)
            await screen(m)
        if time.time() - checked > 60:
            checked = time.time()
            await get(m, "/api/notifications/unread")


async def stop(tasks: list) -> None:
    for task in tasks:
        task.cancel()
    for ended in await asyncio.gather(*tasks, return_exceptions=True):
        # A simulated member that crashed asks for nothing, and the numbers would look good.
        if isinstance(ended, Exception):
            raise ended


def waits_summary(items: list) -> dict:
    out = {}
    for kind in sorted({w[1] for w in items}):
        seconds = [w[3] for w in items if w[1] == kind]
        out[kind] = {"count": len(seconds), "p50_s": round(percentile(seconds, 0.5), 1), "p95_s": round(percentile(seconds, 0.95), 1),
                     "last_s": round(max(seconds), 1), "outcomes": dict(Counter(w[2] for w in items if w[1] == kind))}
    return out


# --- the runs -------------------------------------------------------------------------


async def ladder(members: list, args) -> dict:
    steps = []
    for users in args.steps:
        rows.clear(), waits.clear(), refusals.clear()
        tasks = [asyncio.create_task(person(m, args.warm)) for m in members[:users]]
        await asyncio.sleep(args.warm)
        began, lag = time.time(), 0.0
        while time.time() - began < args.hold:
            tick = time.perf_counter()
            await asyncio.sleep(0.1)
            lag = max(lag, time.perf_counter() - tick - 0.1)
        ended = time.time()
        await stop(tasks)
        kept = [r for r in rows if began <= r[0] < ended]
        steps.append({"users": users, "from": began, "to": ended, **summarize(kept, ended - began),
                      "slowest": by_name(kept)[:6], "waits": waits_summary([w for w in waits if w[0] >= began - args.warm]),
                      "messages": dict(refusals.most_common(8)), "driver_lag_ms": round(lag * 1000)})
        print(f"{users} users: {steps[-1]['rps']} rps, p95 {steps[-1]['p95']} ms, {steps[-1]['error_pct']}% errors", flush=True)
        steps[-1]["recovered_after_s"] = await recovered(members)
        await asyncio.sleep(args.rest)
    return {"steps": steps}


async def login(members: list, args) -> dict:
    async def one(m: dict, n: int) -> None:
        path, body = "/api/web/auth/login", {"email": m["email"], "password": args.password}
        if args.one_address:
            await call("login", "POST", path, None, body, headers={"X-Forwarded-For": f"10.9.{n // 250}.{n % 250 + 1}"})
        else:
            await call("login", "POST", path, None, body, base=DIRECT, headers={"X-Forwarded-For": f"10.9.{n // 250}.{n % 250 + 1}"})

    began = time.time()
    await asyncio.gather(*(one(m, n) for n, m in enumerate(members[:args.count])))
    return {"from": began, "to": time.time(), **summarize(rows, time.time() - began), "messages": dict(refusals)}


async def burst(members: list, args) -> dict:
    act = ask_coach if args.run == "chat" else press_sync
    began = time.time()
    await asyncio.gather(*(act(m, args.limit) for m in members[:args.count]))
    done = sorted(round(w[0] + w[3] - began, 1) for w in waits)
    return {"from": began, "to": time.time(), **summarize(rows, time.time() - began), "waits": waits_summary(waits),
            "finished_after_s": {"first": done[0], "half": done[len(done) // 2], "last": done[-1]},
            "messages": dict(refusals.most_common(8))}


READS = [("/api/today", 5), ("/api/health-metrics?kind=week&offset=0", 3), ("/api/workouts?kind=week&offset=0", 3),
         ("/api/load?kind=week&offset=0", 3), ("/api/calendar", 2), ("/api/schedule?offset=0", 2), ("/api/activities?limit=10", 3),
         ("/api/notifications/unread", 5), ("/api/sync-status", 5), ("/api/chat/history", 2), ("/api/chat/cards", 2),
         ("/api/calories", 4), ("/api/health-day/latest", 4), ("/api/goals", 1), ("/api/records", 1)]


async def steady(members: list, rps: float, seconds: float) -> tuple[float, float]:
    """Requests leave on time whether or not earlier ones were answered, as with real visitors."""
    paths, weights = zip(*READS)
    tasks, began = set(), time.time()
    for n in range(int(rps * seconds)):
        due = began + n / rps
        if due > time.time():
            await asyncio.sleep(due - time.time())
        task = asyncio.create_task(get(random.choice(members), random.choices(paths, weights)[0]))
        tasks.add(task)
        task.add_done_callback(tasks.discard)
    ended = time.time()
    if tasks:
        await asyncio.wait(tasks, timeout=40)
    return began, ended


async def recovered(members: list) -> float:
    """A run that locked the site up must not spoil the next one. How long it took to answer again."""
    began, good = time.time(), 0
    while time.time() - began < 180 and good < 5:
        sent = time.perf_counter()
        status, _ = await get(members[0], "/api/notifications/unread")
        good = good + 1 if status == 200 and time.perf_counter() - sent < 0.5 else 0
        await asyncio.sleep(0.2)
    return round(time.time() - began, 1)


async def crowd(members: list, args) -> dict:
    """N requests in the same instant, one per member. The interesting number is the N at which it stops being merely slow."""
    out = []
    for count in args.steps:
        rows.clear(), refusals.clear()
        began = time.time()
        await asyncio.gather(*(get(members[n % len(members)], "/api/notifications/unread") for n in range(count)))
        out.append({"at_once": count, "from": began, "to": time.time(), **summarize(rows, time.time() - began), "messages": dict(refusals)})
        print(f"{count} at once: all answered after {out[-1]['max']} ms, {out[-1]['error_pct']}% errors", flush=True)
        out[-1]["recovered_after_s"] = await recovered(members)
    return {"steps": out}


async def rate(members: list, args) -> dict:
    stages, rps, held = [], float(args.start), 0.0
    while True:
        rows.clear(), refusals.clear()
        began, ended = await steady(members, rps, args.stage)
        finished = max(time.time(), ended)
        stage = {"asked_rps": round(rps), "from": began, "to": ended, **summarize(rows, finished - began), "slowest": by_name(rows)[:4],
                 "messages": dict(refusals.most_common(5))}
        stages.append(stage)
        print(f"{rps:.0f} rps asked: {stage['rps']} answered, p95 {stage['p95']} ms, {stage['error_pct']}% errors", flush=True)
        stage["recovered_after_s"] = await recovered(members)  # up to 180: past that, "not within three minutes"
        if stage["p95"] > 1000 or stage["error_pct"] > 1 or rps > 1500:
            break
        held, rps = rps, rps * (1.5 if rps < 60 else 1.2)
    print(f"quiet again {stage['recovered_after_s']} s after it stopped")
    return {"stages": stages, "holds_rps": round(held), "breaks_rps": round(rps), "recovered_after_s": stage["recovered_after_s"]}


async def light(members: list, args) -> dict:
    """A few members reading all the time; run.py breaks something meanwhile and cuts the rows by time."""
    async def reader(m: dict) -> None:
        while True:
            await get(m, random.choice(["/api/today", "/api/notifications/unread", "/api/sync-status", "/api/health-metrics?kind=week&offset=0", "/api/chat/history"]))
            await asyncio.sleep(random.uniform(0.3, 1.0))

    async def actor(n: int) -> None:
        while True:
            m = members[args.users + n % (len(members) - args.users)]
            n += 7
            tasks.append(asyncio.create_task(ask_coach(m, args.limit)))
            tasks.append(asyncio.create_task(press_sync(members[(args.users + n) % len(members)], args.limit)))
            await asyncio.sleep(5)

    tasks: list = []
    began = time.time()
    tasks += [asyncio.create_task(reader(m)) for m in members[:args.users]]
    if args.actions:
        tasks.append(asyncio.create_task(actor(0)))
    await asyncio.sleep(args.seconds)
    await stop(list(tasks))
    return {"from": began, "to": time.time(), "rows": rows, "waits": waits, "messages": dict(refusals.most_common(20))}


async def flood(members: list, args) -> dict:
    async def reader(m: dict) -> None:
        while True:
            await get(m, random.choice(["/api/today", "/api/notifications/unread", "/api/sync-status", "/api/workouts?kind=week&offset=0"]))
            await asyncio.sleep(random.uniform(0.3, 1.0))

    async def attacker() -> None:
        while True:
            await call("flood", "GET", "/api/health-metrics?kind=year&offset=0", members[-1])

    readers = [asyncio.create_task(reader(m)) for m in members[:args.users]]
    parts = {}
    for name, parallel in (("before", 0), ("during", args.parallel), ("after", 0)):
        began = time.time()
        attackers = [asyncio.create_task(attacker()) for _ in range(parallel)]
        await asyncio.sleep(args.seconds)
        ended = time.time()
        await stop(attackers)
        mine = [r for r in rows if began <= r[0] < ended]
        parts[name] = {"others": summarize([r for r in mine if r[1] != "flood"], ended - began),
                       "flooder": summarize([r for r in mine if r[1] == "flood"], ended - began)}
    await stop(readers)
    return parts


async def connect(members: list, args) -> dict:
    """Members connecting Garmin while its login page hangs: does everybody else still get answers?"""
    async def one(m: dict) -> None:
        await call("connect", "POST", "/api/garmin/connect", m, {"email": m["email"], "password": "made-up"}, base=DIRECT,
                   headers={"X-Forwarded-For": f"10.8.0.{m['id']}"})

    async def reader(m: dict) -> None:
        while True:
            await get(m, "/api/notifications/unread")
            await asyncio.sleep(0.5)

    readers = [asyncio.create_task(reader(m)) for m in members[:args.users]]
    await asyncio.sleep(8)
    began = time.time()
    # Each from its own address and account, so no limit is in the way.
    connecting = [asyncio.create_task(one(m)) for m in members[args.users:args.users + args.count]]
    await asyncio.sleep(30)
    ended = time.time()
    await stop(connecting + readers)
    others = [r for r in rows if r[1] != "connect"]
    return {"before": summarize([r for r in others if r[0] < began], 8), "during": summarize([r for r in others if r[0] >= began], ended - began),
            "connects": summarize([r for r in rows if r[1] == "connect"], 30), "messages": dict(refusals.most_common(8))}


async def soak(members: list, args) -> dict:
    async def chores() -> None:
        while True:
            for m in random.sample(members, 3):
                tasks.append(asyncio.create_task(press_sync(m, 120)))
                tasks.append(asyncio.create_task(ask_coach(m, 120)))
                tasks.append(asyncio.create_task(health_day(m, random.randint(0, 6))))
            tasks[:] = [t for t in tasks if not t.done()]
            await asyncio.sleep(3)

    tasks: list = []
    background = asyncio.create_task(chores())
    began, ended = await steady(members, args.rps, args.seconds)
    await stop([background] + tasks)
    return {"from": began, "to": ended, **summarize(rows, ended - began), "waits": waits_summary(waits), "messages": dict(refusals.most_common(8))}


async def main() -> None:
    global http
    parser = argparse.ArgumentParser()
    parser.add_argument("run", choices=["ladder", "login", "sync", "chat", "crowd", "rate", "light", "flood", "connect", "soak"])
    parser.add_argument("--steps", type=lambda s: [int(x) for x in s.split(",")], default=[10, 25, 50, 100, 200])
    for name, kind, default in (("warm", float, 10), ("hold", float, 40), ("rest", float, 3), ("count", int, 50), ("limit", float, 300),
                                ("start", float, 20), ("stage", float, 10), ("users", int, 10), ("seconds", float, 60),
                                ("parallel", int, 50), ("rps", float, 30)):
        parser.add_argument(f"--{name}", type=kind, default=default)
    parser.add_argument("--one-address", action="store_true")
    parser.add_argument("--actions", action="store_true")
    parser.add_argument("--out", default="/run-files/result.json")
    args = parser.parse_args()
    seeded = json.load(open("/run-files/sessions.json"))
    args.password, members = seeded["password"], seeded["members"]
    connector = aiohttp.TCPConnector(limit=0, keepalive_timeout=60)
    async with aiohttp.ClientSession(connector=connector, timeout=TIMEOUT, cookie_jar=aiohttp.DummyCookieJar()) as http:
        async with http.get(SITE + "/") as page:
            assets[:] = re.findall(r'(?:src|href)="(/assets/[^"]+)"', await page.text())
        runs = {"ladder": ladder, "login": login, "sync": burst, "chat": burst, "crowd": crowd, "rate": rate, "light": light, "flood": flood, "connect": connect, "soak": soak}
        result = await runs[args.run](members, args)
    with open(args.out, "w") as out:
        json.dump(result, out, ensure_ascii=False)


asyncio.run(main())
