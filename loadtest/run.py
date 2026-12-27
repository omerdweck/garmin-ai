#!/usr/bin/env python3
"""
The load test, from the host. Needs Docker and Python's standard library.

  python3 loadtest/run.py up       [--app PATH]   build, start and fill an isolated copy of production
  python3 loadtest/run.py official [--app PATH]   up, every measurement, down   (the one command)
  python3 loadtest/run.py ladder | crowd | bursts | rate | garmin | failures | flood | connect | soak | isolated
  python3 loadtest/run.py switch [--app PATH] [--set SERVICE.KEY=VALUE]   other code or settings, same data
  python3 loadtest/run.py down                    remove everything it made

--app is a checkout of the application (default: the one this file is in).
The stack is made from that checkout's own docker-compose.prod.yml, so
process counts, limits and networks are production's. What changes, and
only here: every network is internal, nothing is published, all application
containers share two processor cores, and secrets are made up.

Results: loadtest/.run/results/<label>/*.json, and a table on the screen.
"""

import argparse
import base64
import fcntl
import json
import os
import re
import secrets
import shlex
import subprocess
import sys
import threading
import time
from collections import defaultdict
from pathlib import Path

from summary import summarize, table

HERE = Path(__file__).resolve().parent
RUN = HERE / ".run"
PROJECT = "audit-load"
MEMBERS, DAYS = 200, 365
APP_CPUS, STUB_CPUS, DRIVER_CPUS = "0,1", "2,3", "4,5"
FAKED = ["connectapi.garmin.com", "diauth.garmin.com", "sso.garmin.com", "connect.garmin.com", "mobile.integration.garmin.com",
         "api.anthropic.com", "api.telegram.org", "smtp.gmail.com"]
# Applied only where the application's compose file sets no limit. Together
# 3.8 GB, the whole server.
MEMORY = {"api": "300m", "webapp": "500m", "worker": "800m", "worker_coach": "500m", "beat": "250m", "bot": "300m",
          "caddy": "150m", "db": "750m", "redis": "250m"}
# Does not advance while the computer sleeps (on Linux CLOCK_MONOTONIC, on macOS CLOCK_UPTIME_RAW).
AWAKE = getattr(time, "CLOCK_UPTIME_RAW", time.CLOCK_MONOTONIC)
PYTHON = {"api", "webapp", "worker", "worker_coach", "worker_chat", "beat", "bot"}


# --- small tools ------------------------------------------------------------------


def sh(*cmd, check=True, quiet=False, **kw) -> str:
    done = subprocess.run([str(c) for c in cmd], text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE if quiet else None, **kw)
    if check and done.returncode:
        sys.exit(f"failed: {' '.join(map(str, cmd))[:300]}\n{done.stdout[-3000:]}\n{(done.stderr or '')[-3000:]}")
    return done.stdout


def compose(*cmd, **kw) -> str:
    return sh("docker", "compose", "-p", PROJECT, "-f", RUN / "compose.json", *cmd, **kw)


def probe(*cmd, check=True) -> str:
    return compose("exec", "-T", "probe", "python", "/loadtest/probe.py", *cmd, check=check, quiet=True)


def probe_json(*cmd):
    return json.loads(probe(*cmd).strip().splitlines()[-1])


def sql(query: str):
    return probe_json("sql", query)


def stub(path: str, body: dict | None = None) -> dict:
    code = ("import sys,urllib.request as u;b=sys.argv[2].encode() or None;"
            "print(u.urlopen(u.Request('http://stub:8080'+sys.argv[1],data=b)).read().decode())")
    post = json.dumps(body) if body is not None else ("{}" if path.startswith("/reset") else "")
    return json.loads(compose("exec", "-T", "driver", "python", "-c", code, path, post, quiet=True))


def drive(name: str, *cmd, background=False):
    full = ["docker", "compose", "-p", PROJECT, "-f", str(RUN / "compose.json"), "exec", "-T", "driver", "python", "driver.py",
            *map(str, cmd), "--out", f"/run-files/{name}.json"]
    if background:
        return subprocess.Popen(full, stdout=subprocess.DEVNULL)
    subprocess.run(full, check=True)
    return json.loads((RUN / f"{name}.json").read_text())


def container(service: str) -> str:
    return f"{PROJECT}-{service}-1"


def say(text: str) -> None:
    print(f"\n=== {text}", flush=True)


# --- the stack -----------------------------------------------------------------------


def write_secrets() -> None:
    """Made up for this stack, once. Nothing here opens anything else."""
    path = RUN / "app.env"
    if path.exists():
        return
    values = {
        "POSTGRES_USER": "garmin_app", "POSTGRES_PASSWORD": secrets.token_hex(16), "POSTGRES_DB": "garmin_ai", "POSTGRES_HOST": "db",
        "POSTGRES_PORT": "5432", "WEB_DB_PASSWORD": secrets.token_hex(16), "REDIS_HOST": "redis", "REDIS_PORT": "6379",
        "REDIS_PASSWORD": secrets.token_hex(16), "APP_ENV": "production", "SECRET_KEY": secrets.token_hex(32),
        "FERNET_KEY": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
        "TELEGRAM_BOT_TOKEN": "1:made-up", "ANTHROPIC_API_KEY": "made-up", "MINIAPP_DOMAIN": "http://caddy", "MAX_USERS": "1000",
        # The budgets would stop the test half way; what they mean for 200 members is arithmetic, in the report.
        "AI_MONTHLY_BUDGET_USD": "1000000", "MONTHLY_COST_LIMIT_USD": "1000000", "DAILY_MESSAGE_LIMIT": "100000",
        # Seeded sessions must outlive the run.
        "WEB_ACCESS_TOKEN_MINUTES": "1440",
        # Only the counting run imports history, and it does not need the pauses.
        "HISTORY_IMPORT_PAUSE_SECONDS": "0",
    }
    path.write_text("".join(f"{k}={v}\n" for k, v in values.items()))


def render(app: Path, changes: list = ()) -> None:
    """Production's compose file, closed in and tied to two cores."""
    stack = json.loads(sh("docker", "compose", "-p", PROJECT, "-f", app / "docker-compose.prod.yml", "--env-file", RUN / "app.env",
                          "config", "--no-env-resolution", "--format", "json", quiet=True))
    trust = {"SSL_CERT_FILE": "/run-files/certs/ca.pem", "REQUESTS_CA_BUNDLE": "/run-files/certs/ca.pem", "CURL_CA_BUNDLE": "/run-files/certs/ca.pem"}
    files = {"type": "bind", "source": str(RUN), "target": "/run-files"}
    tools = {"type": "bind", "source": str(HERE), "target": "/loadtest", "read_only": True}
    certs = {"type": "bind", "source": str(RUN / "certs"), "target": "/run-files/certs", "read_only": True}
    networks = stack.setdefault("networks", {"default": {}})
    for name in networks:
        networks[name] = {"name": f"{PROJECT}_{name}", "internal": True}
    for name, service in stack["services"].items():
        service.pop("ports", None)
        service["cpuset"] = APP_CPUS
        limited = service.get("mem_limit") or (service.get("deploy", {}).get("resources", {}).get("limits") or {}).get("memory")
        if not limited:
            service["mem_limit"] = MEMORY.get(name, "300m")
        if "env_file" in service:
            service["env_file"] = [{"path": str(RUN / "app.env"), "required": True}]
        if name in PYTHON:
            service["environment"] = {**(service.get("environment") or {}), **trust}
            service.setdefault("volumes", []).append(certs)
    for change in changes:
        where, value = change.split("=", 1)
        name, key = where.split(".")
        stack["services"][name][key] = shlex.split(value) if key == "command" else value
    everywhere = {name: {} for name in networks}
    worker = stack["services"]["worker"]
    stack["services"]["probe"] = {
        **{k: worker[k] for k in ("build", "environment", "env_file")}, "networks": everywhere, "command": ["sleep", "infinity"],
        "user": "0", "cpuset": STUB_CPUS, "volumes": [files, tools],
    }
    stack["services"]["probe"]["environment"] = {**worker["environment"], "PYTHONPATH": "/code:/loadtest", "TZ": "IST-2"}
    own = {"build": {"context": str(HERE)}, "image": f"{PROJECT}-tools"}
    stack["services"]["stub"] = {**own, "command": ["python", "stub.py"], "cpuset": STUB_CPUS, "volumes": [files, tools],
                                 "environment": {"TZ": "IST-2", "PYTHONUNBUFFERED": "1"},
                                 "networks": {name: {"aliases": FAKED} for name in networks}}
    stack["services"]["driver"] = {**own, "cpuset": DRIVER_CPUS, "volumes": [files, tools], "networks": everywhere,
                                   "ulimits": {"nofile": 65536}}
    (RUN / "compose.json").write_text(json.dumps(stack, indent=1))


def switch(app: Path, changes: list) -> None:
    """Other code or other settings on the same, already filled, database. Same schema only."""
    say(f"switching to {app} {changes}")
    render(app, changes)
    compose("build", "-q", quiet=True)
    compose("unpause", "beat", check=False, quiet=True)
    # Removed first: a recreate that fails half way leaves two websites answering.
    wanted = json.loads((RUN / "compose.json").read_text())["services"]
    python = sorted(PYTHON & wanted.keys())  # older code has no worker_chat
    compose("rm", "-s", "-f", *python, "caddy", "driver", "stub", "probe", quiet=True)
    compose("up", "-d", quiet=True)
    for name in python:
        running = json.loads(sh("docker", "inspect", container(name), "--format", "{{json .Config.Cmd}}", quiet=True))
        assert running == wanted[name]["command"], f"{name} runs {running}"
    wait_until_answers()
    compose("pause", "beat", check=False, quiet=True)


def up(app: Path, members: int, days: int, changes: list = ()) -> None:
    RUN.mkdir(exist_ok=True)
    (RUN / "certs").mkdir(exist_ok=True)
    say(f"building {app}")
    write_secrets()
    render(app, changes)
    if (RUN / "compose.json").exists():
        compose("down", "-v", "--remove-orphans", check=False, quiet=True)
    compose("build", "-q")
    if "HANDOFF" not in (RUN / "app.env").read_text():
        with open(RUN / "app.env", "a") as env_file:
            env_file.write(compose("run", "--rm", "--no-deps", "-T", "worker", "python", "-m", "app.core.sealed_keys", quiet=True))
    sh("docker", "run", "--rm", "--network", "none", "-v", f"{HERE}:/loadtest:ro", "-v", f"{RUN}:/run-files", f"{PROJECT}-tools",
       "python", "certs.py", "/run-files/certs", *FAKED)
    say("database and members")
    compose("up", "-d", "db", "redis", "stub", "driver", "probe", quiet=True)
    env = dict(line.split("=", 1) for line in (RUN / "app.env").read_text().splitlines())
    for _ in range(60):
        if "accepting" in compose("exec", "-T", "db", "pg_isready", "-h", "127.0.0.1", "-U", env["POSTGRES_USER"], check=False, quiet=True):
            break
        time.sleep(1)
    compose("exec", "-T", "probe", "alembic", "upgrade", "head", quiet=True)
    sql(f"ALTER ROLE web_rw WITH LOGIN PASSWORD '{env['WEB_DB_PASSWORD']}'")
    subprocess.run(["docker", "compose", "-p", PROJECT, "-f", str(RUN / "compose.json"), "exec", "-T", "probe",
                    "python", "/loadtest/seed.py", str(members), str(days), "/run-files/sessions.json"], check=True)
    say("starting the application")
    compose("up", "-d", quiet=True)
    wait_until_answers()
    # Its memory counts, its schedule would fire into the measurements.
    sh("docker", "pause", container("beat"), quiet=True)
    print(json.dumps(isolated(), indent=1))


def wait_until_answers(seconds: int = 90) -> float:
    began = time.time()
    code = "import urllib.request as u;u.urlopen('http://caddy/api/health',timeout=3)"
    while time.time() - began < seconds:
        if subprocess.run(["docker", "exec", container("driver"), "python", "-c", code], capture_output=True).returncode == 0:
            return time.time() - began
        time.sleep(1)
    sys.exit("the application does not answer")


def isolated() -> dict:
    found = probe_json("isolated")
    assert not found["default_route"] and all("REACHABLE" not in str(v) for v in found.values()), found
    assert "no address" in found["example.com"], found
    return found


# --- watching -------------------------------------------------------------------------


class Watch:
    """Processor and memory of every container, and the queues, while something runs."""

    def __enter__(self):
        self.usage, self.on = [], True
        (RUN / "watch.jsonl").unlink(missing_ok=True)
        subprocess.run(["docker", "exec", "-d", container("probe"), "python", "/loadtest/probe.py", "watch", "/run-files/watch.jsonl"], check=True)
        self.thread = threading.Thread(target=self._sample, daemon=True)
        self.thread.start()
        return self

    def _sample(self):
        names = [container(s) for s in json.loads((RUN / "compose.json").read_text())["services"]]
        while self.on:
            out = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.Name}}\t{{.CPUPerc}}\t{{.MemUsage}}", *names],
                                 capture_output=True, text=True).stdout
            now = time.time()
            for line in out.splitlines():
                name, cpu, memory = line.split("\t")
                amount, unit = re.match(r"([\d.]+)(\w+)", memory).groups()
                mb = float(amount) * {"B": 1e-6, "KiB": 1 / 1024, "MiB": 1, "GiB": 1024}.get(unit, 0)
                self.usage.append((now, name[len(PROJECT) + 1:-2], float(cpu.rstrip("%")), mb))

    def __exit__(self, *_):
        self.on = False
        self.thread.join()
        subprocess.run(["docker", "exec", container("probe"), "sh", "-c",
                        "for p in /proc/[0-9]*; do grep -q 'probe.py.watch' $p/cmdline 2>/dev/null && [ ${p#/proc/} != $$ ] && kill ${p#/proc/}; done; true"],
                       capture_output=True)
        path = RUN / "watch.jsonl"
        self.state = [json.loads(line) for line in path.read_text().splitlines() if line.endswith("}")] if path.exists() else []

    def between(self, began: float, ended: float) -> dict:
        cpu, memory = defaultdict(list), defaultdict(list)
        for when, name, percent, mb in self.usage:
            if began <= when <= ended + 2:
                cpu[name].append(percent)
                memory[name].append(mb)
        states = [s for s in self.state if began <= s["t"] <= ended and "error" not in s]
        peak = {k: max((s[k] for s in states), default=None) for k in
                ("queue_sync", "queue_coach", "unacked", "db", "db_web", "db_active", "db_waiting", "redis_clients", "redis_mb")}
        app = [n for n in cpu if n not in ("stub", "driver", "probe")]
        return {"cpu_avg": {n: round(sum(v) / len(v)) for n, v in cpu.items()}, "memory_mb": {n: round(max(v)) for n, v in memory.items()},
                "app_cpu_avg": round(sum(sum(cpu[n]) / len(cpu[n]) for n in app)), "app_memory_mb": round(sum(max(memory[n]) for n in app)), "peak": peak}


def process_memory() -> dict:
    """Resident memory of every application process, in MB, by container."""
    script = ("for p in /proc/[0-9]*; do r=$(grep VmRSS $p/status 2>/dev/null | tr -s ' \\t' ' ' | cut -d' ' -f2); "
              "[ -n \"$r\" ] && echo ${p#/proc/} $r; done; true")
    out = {}
    for service in ("webapp", "worker", "worker_coach"):
        lines = sh("docker", "exec", container(service), "sh", "-c", script, check=False, quiet=True).splitlines()
        out[service] = {pid: round(int(kb) / 1024, 1) for pid, kb in (line.split() for line in lines) if int(kb) > 20_000}
    return out


def container_memory() -> dict:
    """The most each container ever used, against its limit, and how often the kernel had to kill."""
    out = {}
    for service in json.loads((RUN / "compose.json").read_text())["services"]:
        lines = sh("docker", "exec", container(service), "sh", "-c", "cd /sys/fs/cgroup; cat memory.peak memory.max; grep '^oom_kill ' memory.events",
                   check=False, quiet=True).split()
        if len(lines) == 4 and lines[1] != "max":
            out[service] = {"peak_mb": round(int(lines[0]) / 2**20), "limit_mb": round(int(lines[1]) / 2**20), "killed": int(lines[3])}
    return out


# --- the measurements ------------------------------------------------------------------


def workers_and_site() -> list[str]:
    """Those the application has: older code has no worker_chat."""
    services = json.loads((RUN / "compose.json").read_text())["services"]
    return [name for name in ("worker", "worker_coach", "worker_chat", "webapp") if name in services]


def clean_slate(**control) -> None:
    """Empty queues and caches, default behaviour outside, nothing left from the last measurement."""
    # Restarting the workers drops the delayed tasks they hold in memory; the
    # website may still be stuck on requests from the last measurement.
    compose("stop", "-t", "2", *workers_and_site(), quiet=True)
    probe("sql", "UPDATE garmin_account SET last_sync_at = now() - interval '3 hours'")
    compose("exec", "-T", "probe", "python", "-c", "from app.services.sync_lock import _redis; _redis().flushdb()", quiet=True)
    compose("start", *workers_and_site(), quiet=True)
    wait_until_answers()
    stub("/reset?config=1")
    if control:
        stub("/control", control)
    for _ in range(40):  # both workers take work again
        if probe_json("sql", "SELECT 1 AS ok") and "OK" in compose("exec", "-T", "worker", "celery", "-A", "app.celery_app", "inspect", "ping", "-t", "2", check=False, quiet=True):
            break


def ladder(args) -> dict:
    say("people using the site at the same time")
    clean_slate()
    with Watch() as watch:
        result = drive("ladder", "ladder", "--steps", args.steps, "--hold", args.hold)
    for step in result["steps"]:
        step["machine"] = watch.between(step["from"], step["to"])
    print(table(["people", "req/s", "p50", "p95", "p99", "errors %", "app cpu %", "webapp cpu %", "app MB", "db conns", "web conns", "sync queue", "coach queue", "day p95 s"], [
        [s["users"], s["rps"], s["p50"], s["p95"], s["p99"], s["error_pct"], s["machine"]["app_cpu_avg"], s["machine"]["cpu_avg"].get("webapp"),
         s["machine"]["app_memory_mb"], s["machine"]["peak"]["db"], s["machine"]["peak"]["db_web"], s["machine"]["peak"]["queue_sync"],
         s["machine"]["peak"]["queue_coach"], s["waits"].get("day", {}).get("p95_s")] for s in result["steps"]]))
    return result


LOGINS = ("login 50, own addresses", "login 200, own addresses", "login 50, one address")


def logins(args) -> dict:
    return bursts(args, only=LOGINS)


def queues(args) -> dict:
    return bursts(args, but=LOGINS)


def bursts(args, only=None, but=()) -> dict:
    out = {}
    plan = [("login 50, own addresses", {}, ("login", "--count", 50)), ("login 200, own addresses", {}, ("login", "--count", 200)),
            ("login 50, one address", {}, ("login", "--count", 50, "--one-address")),
            ("sync 200", {}, ("sync", "--count", 200, "--limit", 900)),
            ("coach 50, 15 s an answer", {}, ("chat", "--count", 50, "--limit", 900)),
            # A tenth of the time, so the shape is measured in minutes; times ten is the real wait.
            ("coach 200, 1.5 s an answer", {"claude_latency": 1.5}, ("chat", "--count", 200, "--limit", 900))]
    for name, control, command in plan:
        if name in but or (only and name not in only) or args.only not in name:
            continue
        say(name)
        clean_slate(**control)
        with Watch() as watch:
            result = drive("burst", *command)
        result["machine"] = watch.between(result["from"], result["to"])
        out[name] = result
        print(json.dumps({k: result.get(k) for k in ("p50", "p95", "max", "error_pct", "refused_429", "finished_after_s", "waits", "messages")}, ensure_ascii=False))
        print("queues:", result["machine"]["peak"], "app cpu:", result["machine"]["app_cpu_avg"])
    return out


def scheduled(args) -> dict:
    """A morning: everybody's sync at 08:00 and, five minutes later, everybody's summary. Real time: about half an hour."""
    say("08:00 sync of every member, 08:05 summary for every member")
    clean_slate(new_workout=True)
    before = sql("SELECT coalesce(max(id), 0) AS n FROM usage_event")[0]["n"]
    linked = sql("SELECT count(*) AS n FROM garmin_account WHERE disconnected_at IS NULL")[0]["n"]
    out, marks = {}, {"sync": time.time()}

    def summaries() -> None:
        time.sleep(300)
        marks["summaries"] = time.time()
        sql("UPDATE \"user\" SET daily_summary_hour = extract(hour FROM now() AT TIME ZONE 'Asia/Jerusalem')")
        probe("run", "dispatch_daily_summaries")
        out["summaries"] = follow(marks["summaries"], f"SELECT count(*) AS n FROM usage_event WHERE kind = 'daily_summary' AND id > {before}", linked, "claude")

    second = threading.Thread(target=summaries)
    second.start()
    probe("run", "sync_all_linked_accounts")
    out["morning sync"] = follow(marks["sync"], "SELECT count(*) AS n FROM garmin_account WHERE last_sync_at > now() - interval '2 hours'", linked, "garmin")
    second.join()
    out["summaries written before that member's sync"] = sql(
        "SELECT count(*) AS n FROM usage_event e JOIN garmin_account g USING (user_id) "
        f"WHERE e.kind = 'daily_summary' AND e.id > {before} AND e.created_at < g.last_sync_at")[0]["n"]
    print("summaries written before that member's sync:", out["summaries written before that member's sync"])
    sql('UPDATE "user" SET daily_summary_hour = NULL')
    return out


def follow(began: float, query: str, target: int, service: str, limit: float = 3000) -> dict:
    curve, last = [], -1
    while time.time() - began < limit:
        done = sql(query)[0]["n"]
        if done != last:
            last = done
            curve.append((round(time.time() - began), done))
        if done >= target:
            break
        time.sleep(5)
    seen = stub("/stats")
    out = {"finished": last, "of": target, "seconds": round(time.time() - began), "curve": curve[:: max(1, len(curve) // 20)], "outside": seen["timeline"][service],
           "calls": seen["calls"].get(service), "peak_in_flight": seen["peak_in_flight"].get(service)}
    print(json.dumps({k: v for k, v in out.items() if k != "curve"}))
    return out


def crowd(args) -> dict:
    say("requests in the same instant")
    clean_slate()
    drive("crowd", "crowd", "--steps", "10")  # the first requests after a restart are slow
    with Watch() as watch:
        result = drive("crowd", "crowd", "--steps", "15,30,40,50,60,80,120,200")
    for step in result["steps"]:
        step["machine"] = watch.between(step["from"], step["to"])
    return result


def rate(args) -> dict:
    say("requests a second until it breaks")
    clean_slate()
    with Watch() as watch:
        result = drive("rate", "rate", "--start", 20)
    for stage in result["stages"]:
        stage["machine"] = watch.between(stage["from"], stage["to"])
    print(table(["asked", "answered", "p50", "p95", "p99", "errors %", "webapp cpu %", "db cpu %", "web conns"], [
        [s["asked_rps"], s["rps"], s["p50"], s["p95"], s["p99"], s["error_pct"], s["machine"]["cpu_avg"].get("webapp"),
         s["machine"]["cpu_avg"].get("db"), s["machine"]["peak"]["db_web"]] for s in result["stages"]]))
    print("holds", result["holds_rps"], "breaks at", result["breaks_rps"])
    return result


def garmin(args) -> dict:
    """How many requests each job sends to Garmin, counted at the fake one."""
    say("requests to Garmin, per job")
    clean_slate(garmin_latency=0.02)
    member = args.members
    out = {}

    def count(name: str, task: str, params: list) -> None:
        stub("/reset")
        ran = probe_json("run", task, json.dumps(params), "--wait")
        time.sleep(1)
        calls = stub("/stats")["calls"].get("garmin", {})
        out[name] = {"total": sum(calls.values()), "calls": calls, "task": ran}
        print(f"{name}: {out[name]['total']}  {calls}  {'' if ran['ok'] else ran}")

    count("sync, nothing new", "sync_one_user_task", [member])
    count("watch check, nothing new", "check_watch_upload_task", [member])
    count("health day not in the cache", "health_day_task", [member, 1])
    count("health day in the cache", "health_day_task", [member, 1])
    workout = sql(f"SELECT max(id) AS id FROM activity WHERE user_id = {member} AND (detail IS NULL OR detail::text = 'null') AND activity_type = 'running'")[0]["id"]
    count("one workout's page, first time", "fetch_activity_detail_task", [workout])
    sql(f'UPDATE "user" SET gender_garmin = NULL WHERE id = {member}')
    count("sync, first ever (reads the profile)", "sync_one_user_task", [member])
    stub("/control", {"new_workout": True})
    count("sync that brings one workout (with its page)", "sync_one_user_task", [member - 1])
    time.sleep(8)  # the workout's own task starts 5 seconds later
    out["sync that brings one workout (with its page)"].update(total=(t := stub("/stats")["calls"]["garmin"]) and sum(t.values()), calls=t)
    print("  with its page:", out["sync that brings one workout (with its page)"]["total"])
    stub("/control", {"new_workout": False})
    count("30-day backfill", "backfill_user_history_task", [member])
    sql(f"DELETE FROM daily_metric WHERE user_id = {member}")
    sql("INSERT INTO history_import (user_id, newest_date, oldest_date, next_date, activities_done, activities_imported, days_total, days_done, days_fetched, status, created_at, updated_at) "
        f"VALUES ({member}, current_date - 1, current_date - 407, current_date - 1, false, 0, 407, 0, 0, 'pending', now(), now())")
    count("history import, first chunk of 25 days", "import_history_chunk_task", [member])
    count("history import, a later chunk", "import_history_chunk_task", [member])
    return out


# --- things that fail ---------------------------------------------------------------------


def phases(result: dict, marks: dict) -> dict:
    """Cuts one run at the moments something was broken and mended."""
    out, names = {}, list(marks)
    for name, following in zip(names, names[1:] + [None]):
        began, ended = marks[name], marks[following] if following else result["to"]
        out[name] = summarize([r for r in result["rows"] if began <= r[0] < ended], ended - began)
    mended = marks.get("after")
    if mended:
        bad = [r[0] + r[3] / 1000 for r in result["rows"] if (r[2] == 0 or (r[2] >= 400 and r[2] != 429)) and r[0] + r[3] / 1000 > mended]
        out["last_error_after_mending_s"] = round(max(bad) - mended, 1) if bad else 0
    asked = defaultdict(lambda: defaultdict(int))
    for when, kind, outcome, _ in result["waits"]:
        asked[kind][outcome] += 1
    out["waits"], out["messages"] = asked, result["messages"]
    return out


def break_and_mend(name: str, broken, mended, seconds: float = 25, after: float = 60, actions=True, **control) -> dict:
    say(name)
    clean_slate(claude_latency=2, **control)
    run = drive("light", "light", "--users", 10, "--seconds", 15 + seconds + after, "--limit", after + seconds, *(["--actions"] if actions else []), background=True)
    time.sleep(5)
    marks = {"before": time.time()}
    time.sleep(10)
    marks["during"] = time.time()
    broken()
    time.sleep(max(0, seconds - (time.time() - marks["during"])))
    mended()
    marks["after"] = time.time()
    run.wait()
    out = phases(json.loads((RUN / "light.json").read_text()), marks)
    out["left"] = probe_json("state")
    out["stuck_locks"] = [k for k in probe_json("keys")["families"] if "lock" in k]
    print(json.dumps(out, ensure_ascii=False, indent=1))
    return out


def failures(args) -> dict:
    out = {}

    def service(verb):
        return lambda name: (lambda: sh("docker", verb, *(["-t", "1"] if verb == "stop" else []), container(name), quiet=True))

    stopping, starting, killing = service("stop"), service("start"), service("kill")
    out["Redis stops"] = break_and_mend("Redis stops for 25 seconds", stopping("redis"), starting("redis"))
    out["Postgres stops"] = break_and_mend("Postgres stops for 25 seconds", stopping("db"), starting("db"))
    out["worker is killed"] = break_and_mend("the sync worker is killed for 25 seconds", killing("worker"), starting("worker"))
    out["Garmin hangs"] = break_and_mend("Garmin stops answering for 60 seconds", lambda: stub("/control", {"garmin_mode": "hang"}),
                                         lambda: stub("/control", {"garmin_mode": "ok"}), seconds=60, after=60)
    out["Claude hangs"] = break_and_mend("Claude stops answering for 60 seconds", lambda: stub("/control", {"claude_mode": "hang"}),
                                         lambda: stub("/control", {"claude_mode": "ok"}), seconds=60, after=260)
    out["Claude 529"] = break_and_mend("Claude is overloaded (529) for 25 seconds", lambda: stub("/control", {"claude_mode": "529"}),
                                       lambda: stub("/control", {"claude_mode": "ok"}))
    out["Garmin refuses"] = garmin_refuses()
    return out


def full(args) -> dict:
    """Redis at its memory limit: what still works for a member, and does it mend itself?"""
    say("Redis is full")
    clean_slate(claude_latency=2)
    limit = int(compose("exec", "-T", "probe", "python", "-c",
                        "from app.services.sync_lock import _redis; print(_redis().config_get('maxmemory')['maxmemory'])", quiet=True))
    if not limit:
        print("this version sets no limit")
        return {"limit": 0}
    fill = ("from app.services.sync_lock import _redis\nr=_redis(); n=0\n"
            "for size in (100000, 1000, 50):\n"
            "    try:\n        while True: r.set(f'ballast:{n}', 'x'*size); n+=1\n    except Exception as e: print(size, n, e)")
    out = {"limit_mb": limit / 2**20, "one_health_day_kb": None}
    for when in ("before", "full", "emptied"):
        if when == "full":
            print(compose("exec", "-T", "probe", "python", "-c", fill, quiet=True))
        if when == "emptied":
            compose("exec", "-T", "probe", "python", "-c",
                    "from app.services.sync_lock import _redis; r=_redis(); [r.delete(k) for k in r.scan_iter('ballast:*')]", quiet=True)
            wait_until_answers()
            time.sleep(10)
        result = drive("full", "light", "--users", 5, "--seconds", 25, "--limit", 20, "--actions")
        out[when] = {**summarize(result["rows"], 25), "messages": result["messages"], "waits": [[w[1], w[2]] for w in result["waits"]]}
        print(when, json.dumps({k: out[when][k] for k in ("statuses", "messages", "waits")}, ensure_ascii=False))
    out["worker_says"] = [line[-200:] for line in compose("logs", "--since", "80s", "--no-log-prefix", *workers_and_site()[:-1], check=False, quiet=True).splitlines()
                          if "OOM command" in line or "Unrecoverable" in line][:5]
    print(out["worker_says"])
    return out


def garmin_refuses() -> dict:
    """What one scheduled sync does to an account when Garmin answers with an error, before any retry."""
    out = {}
    for mode in ("429", "data-429", "500", "401", "hang"):
        say(f"Garmin answers {mode} to a scheduled sync")
        clean_slate(garmin_mode=mode, garmin_latency=0.05)
        members = [11, 12, 13]
        linked = "SELECT count(*) AS n FROM garmin_account WHERE user_id IN (11, 12, 13)"
        saved = sql("SELECT user_id, encrypted_token FROM garmin_account WHERE user_id IN (11, 12, 13)")
        for m in members:
            probe("run", "sync_one_user_task", json.dumps([m]))
        time.sleep(75 if mode == "hang" else 20)
        seen = stub("/stats")["calls"].get("garmin", {})
        paused = "garmin-throttled" in probe_json("keys")["families"]
        errors = sql("SELECT user_id, last_sync_error, last_sync_at > now() - interval '5 minutes' AS marked_synced FROM garmin_account WHERE user_id IN (11, 12, 13)")
        # Does the check of the watch, every half hour, notice that Garmin refuses?
        stub("/reset")
        probe("run", "check_watch_upload_task", "[21]", "--wait")
        polled = stub("/stats")["calls"].get("garmin", {})
        out[mode] = {
            "accounts_before": len(saved), "accounts_after": sql(linked)[0]["n"], "requests": seen,
            "all_syncs_paused": paused, "account_rows": errors,
            "watch_check": {"requests": polled, "all_syncs_paused": "garmin-throttled" in probe_json("keys")["families"]},
            "told": sql("SELECT user_id, text FROM notification WHERE kind = 'account' AND created_at > now() - interval '2 minutes'"),
            "worker_says": [line[-300:] for line in compose("logs", "--since", "90s", "--no-log-prefix", "worker", check=False, quiet=True).splitlines()
                            if re.search(r"rejected|raised|Retry|throttl", line)][:6],
        }
        for row in saved:  # put back whatever the sync removed
            sql(f"INSERT INTO garmin_account (user_id, encrypted_token, linked_at) VALUES ({row['user_id']}, '{row['encrypted_token']}', now()) ON CONFLICT DO NOTHING")
        print(json.dumps(out[mode], ensure_ascii=False, indent=1))
    stub("/reset?config=1")
    return out


def flood(args) -> dict:
    out = {}
    for parallel in (50, 100):
        say(f"one member sends {parallel} requests at a time, without stopping")
        clean_slate()
        out[parallel] = drive("flood", "flood", "--users", 10, "--seconds", 20, "--parallel", parallel)
        flood_table(out[parallel])
    return out


def flood_table(result: dict) -> None:
    print(table(["", "others p50", "others p95", "others errors %", "flooder req/s", "flooder 429"], [
        [k, v["others"]["p50"], v["others"]["p95"], v["others"]["error_pct"], v["flooder"]["rps"], v["flooder"]["refused_429"]] for k, v in result.items()]))


def connect(args) -> dict:
    say("15 members connect Garmin while its login page hangs")
    clean_slate(garmin_login_mode="hang")
    result = drive("connect", "connect", "--count", 15, "--users", 10)
    print(json.dumps(result, ensure_ascii=False, indent=1))
    compose("restart", "-t", "1", "webapp", quiet=True)
    wait_until_answers()
    return result


def soak(args) -> dict:
    say(f"steady use for {args.soak} seconds")
    clean_slate(garmin_latency=0.02, claude_latency=0.2)
    first_state, first_keys, memory = probe_json("state"), probe_json("keys"), []
    run = drive("soak", "soak", "--rps", args.soak_rps, "--seconds", args.soak, background=True)
    began = time.time()
    while run.poll() is None:
        memory.append({"at": round(time.time() - began), **process_memory()})
        time.sleep(20)
    time.sleep(20)
    result = json.loads((RUN / "soak.json").read_text())
    result.update(memory=memory, state_before=first_state, state_after=probe_json("state"), keys_before=first_keys, keys_after=probe_json("keys"))
    totals = [(m["at"], *(round(sum(m[s].values())) for s in ("webapp", "worker", "worker_coach"))) for m in memory]
    print(table(["second", "webapp MB", "worker MB", "coach MB"], totals[:: max(1, len(totals) // 12)]))
    print("before:", first_state, "\nafter: ", result["state_after"], "\nkeys that never expire:", result["keys_after"]["no_expiry"],
          "\nkey families:", result["keys_after"]["families"], "\nbytes:", result["keys_after"]["bytes"])
    return result


# --- the command line ------------------------------------------------------------------------


def main() -> None:
    measurements = {"isolated": lambda a: isolated(), "ladder": ladder, "bursts": bursts, "logins": logins, "queues": queues, "scheduled": scheduled, "crowd": crowd, "rate": rate, "garmin": garmin,
                    "failures": failures, "full": full, "refuses": lambda a: garmin_refuses(), "flood": flood, "connect": connect, "soak": soak}
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=["up", "switch", "down", "stop", "official", *measurements])
    parser.add_argument("--app", type=Path, default=HERE.parent)
    parser.add_argument("--label", default="", help="folder name for the results; default: the application's commit")
    parser.add_argument("--members", type=int, default=MEMBERS)
    parser.add_argument("--days", type=int, default=DAYS)
    parser.add_argument("--set", action="append", default=[], metavar="SERVICE.KEY=VALUE",
                        help="change one setting of the application's compose file, e.g. worker_coach.mem_limit=600m")
    parser.add_argument("--steps", default="10,25,50,100,200")
    parser.add_argument("--only", default="", help="for queues and logins: just the ones whose name contains this, e.g. 'sync'")
    parser.add_argument("--hold", type=float, default=40)
    parser.add_argument("--soak", type=float, default=600)
    parser.add_argument("--soak-rps", type=float, default=15)
    args = parser.parse_args()
    app = args.app.resolve()
    RUN.mkdir(exist_ok=True)
    only_one = open(RUN / "lock", "w")  # two measurements at once would spoil each other
    try:
        fcntl.flock(only_one, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        sys.exit("another run is still going")
    # The computer must not fall asleep in the middle; this ends with the run.
    if sys.platform == "darwin":
        subprocess.Popen(["caffeinate", "-i", "-w", str(os.getpid())])
        if "Battery Power" in sh("pmset", "-g", "batt", check=False, quiet=True):
            print("WARNING: on battery. The processor is slower and closing the lid stops everything: not for official numbers.")
    label = args.label or sh("git", "-C", app, "rev-parse", "--short", "HEAD", check=False, quiet=True).strip() or "unnamed"
    results = RUN / "results" / label
    results.mkdir(parents=True, exist_ok=True)

    def measure(name: str) -> None:
        # A computer that slept: its clock went on, the time it was awake did not.
        clock, awake = time.time(), time.clock_gettime(AWAKE)
        result = measurements[name](args)
        slept = round(time.time() - clock - (time.clock_gettime(AWAKE) - awake), 1)
        if slept > 1:
            print(f"\nVOID: the computer slept for {slept} seconds during {name}. Run it again.")
        result = {"slept_seconds": slept, "load_average": os.getloadavg(), "memory": container_memory(), "result": result}
        (results / f"{name}.json").write_text(json.dumps(result, ensure_ascii=False, indent=1))

    if args.command == "down":
        compose("down", "-v", "--remove-orphans")
    elif args.command == "stop":
        compose("unpause", "beat", check=False, quiet=True)
        compose("stop", "-t", "2", quiet=True)
    elif args.command == "up":
        up(app, args.members, args.days, args.set)
    elif args.command == "switch":
        switch(app, args.set)
    elif args.command == "official":
        up(app, args.members, args.days, args.set)
        for name in ("isolated", "ladder", "crowd", "rate", "bursts", "flood", "connect", "garmin", "failures", "soak"):
            measure(name)
        compose("down", "-v", "--remove-orphans", quiet=True)
    else:
        measure(args.command)
    if args.command not in ("down", "stop", "up", "switch"):
        print(f"\nsaved in {results}")


if __name__ == "__main__":
    os.chdir(HERE)
    main()
