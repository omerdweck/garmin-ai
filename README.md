# Garmin AI

A Telegram bot that turns a Garmin watch into a personal training coach.

People link their own Garmin account through a chat conversation, then either
tap a button for a specific number or talk to an AI coach that reads their
real training data and builds plans around it. It runs for a small, invited
group — around ten people — on a single small server.

> **Note on scope.** This is a personal project run by an individual, not a
> product. It stores other people's health data, uses an unofficial Garmin
> interface, and offers no warranty or uptime guarantee. If you are thinking
> of running it for anyone but yourself, read [Operating it for other
> people](#operating-it-for-other-people) first.

---

## What it does

**Instant lookups** — one tap each, answered straight from the database with
no AI call: resting heart rate, steps, sleep breakdown, recovery, the week so
far, a full metrics snapshot, and a browsable workout history with
per-exercise muscle groups for strength sessions.

**Training load** — Garmin's own acute (7-day) and chronic (28-day) load,
training status, load balance, readiness score and recommended recovery time.
Read from Garmin rather than derived from stored activities: an acute:chronic
ratio computed from durations would be a worse version of a number Garmin
already produces from sensor data we never see. The ratio is what makes a
week heavy or light *for that person* — the same 300 is overreaching for one
user and a taper for another.

**Manual workout entry** — for sessions done without the watch. Buttons for the
common cases, typed input for everything else, stored in the same table as
Garmin's own workouts with the fields it cannot know left NULL rather than
guessed. The entry screen warns up front that this is only for workouts the
watch did not record, because nothing merges a manual row with a Garmin one
that arrives later.

**An AI coach** — a real conversation. It calls tools to read the user's
metrics, training load, workouts, goal and saved training plans, so its
answers cite actual numbers rather than generalities. It remembers a stated
goal ("sub-50 10K by December") and the plans it prescribes, across
conversations.

A plan the coach writes is a **proposal**, not a decision. It is stored
inactive and enters tracking only when the user presses approve — so revising
it during a conversation never disturbs the plan they are currently following,
and the daily summary never announces a commitment nobody made.

It is not, and does not present itself as, medical advice — the system prompt
sends anything health-related to a professional rather than reasoning about
it.

**Calorie tracking** — entirely optional, and off unless the user sets a
target. Intake is logged by hand against Garmin's *total* daily expenditure,
not workout calories: comparing a 2,000 kcal intake against a 400 kcal workout
would report an enormous surplus every day. Up to three daily reminders, and an
offer to stop tracking after five silent days rather than nagging someone who
has given up. A day the watch was not worn has no balance and says so — the
user can type the real figure or use their own weekly average, both labelled as
such.

**Personal meal plans** — 2-3 options per meal slot rather than a fixed weekly
menu, because what is in the fridge decides. Tracked and revised like a
training plan.

**Automatic syncing** — twice daily, plus a manual button. Every sync reports
when the *watch* last uploaded to Garmin, and warns when that was long enough
ago to be the real reason data looks stale.

**A daily summary** — a short end-of-day message at an hour each user picks.

**A message after every workout** — the workout's numbers, two to four
sentences from the coach (compared with recent similar workouts and with what
the plan said for that day), and any rewards or personal records it earned,
all in one message. A light check every 30 minutes (06:10-21:40) asks Garmin
only "when did the watch last upload?" and syncs only when the answer is
new, so the message arrives within half an hour of the upload. Rewards —
distance milestones, workout counts, weekly streaks, a first workout in a
new sport — are pure Python and are judged by the workout that *crossed*
the line, so a month of imported history never turns into a shower of old
milestones. Switchable in Settings → 📣.

**Workouts on the watch, for every sport** — when the coach prescribes a
session it builds it as a structured workout (running, walking, hiking,
cycling, swimming, strength, HIIT, yoga, mobility, cardio), and the athlete
gets a preview with buttons: 📲 to the watch (today, tomorrow, or the day it
was planned for), 📄 a file, or 🗑. The "🏋️ בנה אימון" button builds one
from a few taps: sport, by time (a preset, or typed: "1:15") or by distance
(typed: "5.5" km, or metres for swimming), focus. Every workout gets a day:
📅 opens the next seven days, then 💾 saves it in the bot or 📲 also puts it
on the Garmin calendar; every step has ↩️ back.

**A training week built with the coach** — "🗓 בניית לו״ז עם המאמן": the
athlete says what they want ("3 strength sessions, each a different muscle
group, and 2 runs for endurance"), and the coach builds the whole dated week
in one call (`build_week`) from that and their data. Changes are asked for in
the same conversation and replace the proposal. Then it is reviewed workout
by workout (📲 to the watch / 💾 keep in the bot / ⏭ skip, with ◀️ ▶️) or
all at once.

**🗓 לו״ז אימונים שבועי** — Sunday to Saturday, with ◀️ ▶️ between weeks:
every workout actually done (planned or not), what is planned (💾 / 📲),
and ⏭ for a planned workout that was not done. ➕ adds one to any day from
today; each planned workout opens with ✏️ change it with the coach (the old
version goes when the new one is kept - from the watch too), 📅 move it, or
🗑 delete it (asked first; also removed from the watch). **📈 סיכום שבועי**
counts the week's workouts by type.

**Anomaly alerts** — after every sync, six rules compare the last few days
with the athlete's *own* previous four weeks: HRV falling three days in a
row to below their usual, resting HR 5+ above their usual on two of three
days, two poor nights out of three, Body Battery not recharging above 50
for three days, easy runs needing clearly more heartbeats per metre than
their usual easy runs, and a jump in training load or weekly volume. An
episode is announced once however long it lasts, several rules firing
together are one message, and there is at most one alert a day. The
message shows the numbers against their normal, a short note from the
coach about the next planned sessions, and a fixed line that it is not
medical advice. Switchable in Settings → 📣.

**Owner controls** — signup by owner approval, a user cap, per-user message
and cost ceilings, and per-call cost accounting.

---

## Architecture

Six containers, one `docker compose` stack:

| Service | What it is |
|---|---|
| `bot` | The Telegram bot (long polling). The product. |
| `api` | FastAPI. Serves the paused website's auth/Garmin endpoints and `/health`. |
| `worker` | Celery worker — Garmin syncs, backfills, daily summaries. |
| `beat` | Celery scheduler — twice-daily sync, hourly summary and calorie-reminder dispatch. |
| `db` | PostgreSQL 16. Publishes no port. |
| `redis` | Celery broker. Publishes no port. |

```
Telegram  ──►  bot  ──┐
                      ├──►  PostgreSQL
Celery beat ──► worker┘         ▲
                  │             │
                  ├──► Garmin Connect (unofficial API)
                  └──► Anthropic API (coach + daily summary)
```

The bot calls the service layer directly rather than going through the API
over HTTP — it is the same trusted codebase, so a network hop and a second
auth mechanism would buy nothing.

### Layout

```
backend/app/
  bot/                Telegram bot, one module per area:
    common.py         menu buttons, keyboards, the account gate
    onboarding.py     /start, terms, join requests, linking Garmin
    admin.py          owner-only /admin
    metrics.py        metrics buttons and quick lookups (no AI)
    activities.py     workouts by type, details, records
    manual_activity.py    adding a workout by hand
    calories.py       calorie tracking and reminders
    plans.py          training plans
    preferences.py    settings and account actions
    coach.py          chat with the AI coach
    application.py    registers every handler (order matters)
  bot_concurrency.py  Users in parallel, each user in order
  bot_texts.py        Long user-facing copy (welcome, terms) — Hebrew
  tasks.py            Celery tasks: sync, backfill, daily summary
  celery_app.py       Celery config and the beat schedule
  core/
    claude_client.py  The coach: tool definitions, tool loop, usage metering
    claude_prompts.py System prompts
    claude_pricing.py Per-model token prices
    garmin_client.py  The only module that imports garminconnect
    crypto.py         Fernet encryption for stored Garmin tokens
    config.py         Every environment variable, in one place
  models/             SQLModel tables
  services/
    garmin_sync.py    Pull from Garmin, upsert into our tables
    metrics_view.py   Format metrics for Telegram (no AI involved)
    activity_view.py  Format workouts, per type
    manual_activity.py    Workouts entered by hand, and parsing what was typed
    plan_view.py      Render, approve and delete training plans
    calorie_tracking.py   Intake, burn, the balance and its sources
    meal_plan_view.py Render and delete a meal plan
    account_lifecycle.py  Link / disconnect / delete
    signup_control.py Join requests, owner approval and the user cap
    usage_limits.py   Per-user quotas and the usage report
    admin_view.py     Owner-facing reports
  routers/            FastAPI endpoints (website, currently paused)
backend/tests/        pytest suite (see "Tests" below)
backend/tools/        One-off developer scripts, never run in production
scripts/
  deploy.sh           Pull, build, migrate, recreate, verify
  backup.sh           Encrypted nightly database dump
  restore.sh          Decrypt a backup (needs the private key)
  install-backup.sh   Install the nightly systemd timer
```

### Design decisions worth knowing

**Buttons never call the AI.** Restating numbers the database already holds
exactly is the easiest way to spend tokens on nothing. Claude is reserved for
the conversational path, where interpretation is the actual product.

**Every Claude tool is scoped to one `user_id`, bound from the caller.** The
model never supplies or influences whose data is read. That is what makes one
bot safe to run for many people.

**All timestamps and uniqueness are per user.** `(user_id, date)`,
`(user_id, garmin_activity_id)`, `(user_id, discipline, is_active)` — two people can
even link the same Garmin account without colliding.

**Garmin passwords are never stored.** They are used once to log in, then an
encrypted session token is stored instead. The Telegram message containing
the password is deleted from the chat immediately.

**Absence is stored, never inferred.** A rest day is a row saying "rest", not
a missing row. A day with no burn figure has no balance rather than a zero. A
manual workout's heart rate is NULL rather than a guess. In each case the
alternative would have the system asserting something nobody measured.

**One source per number.** Calorie intake is only ever what the user typed,
even though Garmin exposes a food log — that log is empty for most people, and
a figure that is part typed and part imported is one the user cannot explain
or correct. Burn is the opposite case and comes from Garmin, because a watch
measures expenditure better than a person estimates it.

**Nothing the coach writes takes effect on its own.** Training plans wait for
approval; calorie tracking does nothing until a target is set; a stale
Garmin figure is never silently replaced by an estimate. The model proposes,
the user decides.

**Claude's cached prefix is kept byte-stable.** The current date goes in the
user turn, never the system prompt — a date inside the cached prefix would
change daily and silently destroy every cache hit.

---

### The iPhone lock screen widget

iOS lets only installed apps draw on the lock screen, so the widget is a small
script (`frontend/src/widget/lockscreen.js`) that the member runs in
[Scriptable](https://apps.apple.com/app/scriptable/id1405459188). The settings
page makes a copy of it with a personal key inside. The key opens
`GET /api/widget/data` and nothing else, is stored only as a hash, and can be
cancelled on the same page. If the last Garmin sync is over an hour old, the
widget's request also asks for a new one (06:00-23:00).

## Running it locally

Requires Docker and Docker Compose.

```bash
cp .env.example .env      # then fill in the values it documents
docker compose up --build -d
docker compose exec api alembic upgrade head
curl http://localhost:8000/health
```

You will need, at minimum, a `TELEGRAM_BOT_TOKEN` from
[@BotFather](https://t.me/BotFather). Without `ANTHROPIC_API_KEY` everything
works except the coach and the daily summary.

`.env.example` documents every variable, which are optional, and how to
generate the ones that must be random.

### Migrations

Schema changes are Alembic migrations, generated **locally** and only ever
applied in production:

```bash
docker compose exec api alembic revision --autogenerate -m "what changed"
docker compose exec api alembic upgrade head
```

Two recurring gotchas:

- autogenerate does not add `import sqlmodel`, which the generated file needs
  for `AutoString` columns. Add it by hand.
- `docker-compose.prod.yml` has no bind mounts, so running autogenerate on
  the server writes the file inside a container that `--rm` then deletes.

### Tests

```bash
docker compose --profile test run --rm tests
```

Runs `ruff` and `pytest` against a throwaway Postgres that lives in memory
and disappears with the container. The test services have no `env_file`, so
they never see a real secret, and `tests/conftest.py` refuses any database
whose name does not end in `_test` — every test ends by dropping all tables.

On GitHub a pull request runs only the tests its change can affect, and `main`
runs all of them after the merge (`.github/workflows/ci.yml`; the choice is
made in `scripts/ci-tests.sh`). A red X means: do not deploy that commit.

What is covered, chosen by what would hurt most if it broke silently:

- **No coach tool can read or change another user's data** — and a new
  `get_` tool that is not added to the check fails the suite.
- **Account deletion leaves no row behind** in any user-owned table, and a
  new table that the test does not fill fails it. The join request goes
  too, so a returning person needs the owner's approval again.
- **Users run in parallel, each user in order** — one person's slow coach
  answer does not hold up anyone else, and two messages from the same
  person are never handled at once. Background syncs take a per-user lock,
  and every task has a time limit.
- **"Today" is the Israeli date**, including just after midnight, and no
  module reads the server clock directly.
- **Migrations build exactly the schema the models describe** — a model
  column with no migration passes every other test and crashes production.
- The Sunday-first week, coach plans staying drafts until approved, one
  stale-watch warning per episode, and every entry point importing.

`tools/capture_garmin_fixtures.py` saves real, scrubbed Garmin responses
for one workout into `tests/fixtures/garmin/`, for building against the
undocumented per-workout endpoints. Run it once, then read the files before
committing them.

---

## Deployment

Production runs from `docker-compose.prod.yml`, which differs from the
development file by removals: no bind mounts (the image carries the code, so
what runs is exactly what was built), no `--reload`, and the API bound to
`127.0.0.1` only.

Deploy with the script, never with a bare `docker compose up -d`:

```bash
./scripts/deploy.sh
```

Containers there run without root, with a memory limit each, and Caddy shares
a network with the web process only. Redis needs `REDIS_PASSWORD` in `.env`;
without it the deploy stops before changing anything.

It checks `.env`, pulls, builds, migrates, **force-recreates**, and then verifies what is
actually running. That last part is not ceremony: plain `up -d` repeatedly
reported every service as "Started" while the containers kept running the
previous image, so a deploy that changed nothing looked identical to one that
worked.

### Server setup

Any small VPS will do — measured usage is well under 1 GB of RAM across all
six containers. The steps are: a non-root sudo user, key-only SSH with root
login and password auth disabled, `ufw` allowing only port 22, `fail2ban`,
unattended upgrades, Docker Engine, a read-only GitHub deploy key, and
`.env`.

Note that **Docker bypasses ufw** by writing iptables rules directly. The
real protection for the API is binding it to `127.0.0.1` in the compose file,
not the firewall.

### Backups

`scripts/install-backup.sh` installs a systemd timer that dumps the database
nightly, encrypted.

Encryption is public-key: the private half is generated on the operator's
laptop and never uploaded, so **the server can write backups and cannot read
them**. A stolen disk or a compromised server yields ciphertext. A passphrase
in `.env` would have sat next to the data it protects.

The trade-off is absolute: lose that private key and every backup is
permanently unreadable. There is no recovery path, by design.

```bash
./scripts/restore.sh garmin_ai-20260906-033000.sql.gz.enc
```

---

## Operating it for other people

Handing this to friends changes what it is. Some of this is built; some is
your responsibility.

**Built in:**

- **Signup by approval.** A newcomer taps "request access" and the owner
  approves them by name, with their Telegram handle and numeric chat id shown
  — the id being the part nobody can choose. This replaced a shared invite
  code: a code forwarded in a group chat stops being a secret and the owner
  never finds out, where an approval names the person before they are in.
  A rejected request is not reopened by asking again.
- **A hard user cap.** `MAX_USERS` is checked before a request is even sent,
  and `/auth/register` on the paused website is closed outright — an
  anonymous HTTP caller cannot obtain an approval, so leaving it open would
  be a way around the only gate the design has.
- **Per-user ceilings.** A monthly cost cap in dollars, checked *before* the
  API call. The owner can give one user another ceiling, or 0 to block the
  coach, from the dashboard or with `/admin limit <id> <usd>`.
- **Cost accounting per API call**, recorded at the one choke point every
  request passes through, so tool-loop rounds are counted rather than missed.
- **`/admin`** — usage per user, quota changes, and full deletion. Answers
  non-owners with silence rather than a refusal, which would confirm it
  exists.
- **Complete deletion.** The table list is derived from the model metadata,
  so a future table cannot be forgotten.

**Still yours to handle:**

- **Garmin's terms.** The connection uses an unofficial, reverse-engineered
  interface. Using it may not be consistent with Garmin's terms of service,
  and Garmin rate-limits by IP — which in production means one address for
  everybody. Onboard one or two people a day, not five in an evening: each
  new user triggers a 30-day backfill of roughly 120 Garmin calls.
- **You are the support desk.** There is nobody else.
- **You can read everyone's data,** and the terms of use say so plainly.
  Anyone you invite should understand that before they link an account.
- **Rate limiting** if you ever expose the API. `/auth/register` and
  `/auth/login` need it at the reverse proxy; an HTTP endpoint has no
  equivalent of the bot's per-conversation attempt counter.

---

## Conventions

- **Code comments and docstrings are English.** User-facing bot text is
  Hebrew.
- **Comments explain *why*.** What the code does is in the code.
- **Every environment variable flows through `app/core/config.py`.** Nothing
  reads `os.environ` directly, so "where does configuration come from" has
  one answer.
- **Concurrency: across users, never within one.** The bot handles updates
  from different people in parallel but each person's own updates strictly
  in order (`app/bot_concurrency.py`) — plain concurrency would let two quick
  messages both pass the quota check and race through a form. A user who
  writes again while the coach is still answering is told it was received.
  Coach calls run on their own thread pool (`COACH_MAX_CONCURRENT`, default
  8) with one shared Anthropic client. In the worker, a Redis lock allows
  one Garmin sync per user at a time, and every task has a hard time limit.
- **Unprompted messages go through one pipeline.** Something that happened
  (a synced workout, a drifting metric) is recorded once as a `coach_event`
  — unique per user and key, so a re-run cannot send it twice — and
  `services/coach_events.deliver` decides whether it is sent: the user's
  switches in Settings, at most one anomaly alert per Israeli day, the
  user's monthly cost limit, and whether the account is still connected. Sent
  messages carry a "💬 talk about it" button and are filed in the chat
  history, so the coach knows what the user is replying to.
- **The coach has a long-term memory, and the athlete can see all of it.**
  `athlete_profile` holds structured facts (sports, free days, equipment,
  pool length, FTP, limitations) and `coach_note` short facts the coach
  chose to remember — only what the athlete said, never conclusions.
  `/profile` shows everything with a delete button per note. In the prompt
  the profile sits *after* the cache breakpoint, so the cached prefix stays
  identical for every user.
- **Deep sleep comes from data we already had.** Sleep score, SpO2,
  respiration, restlessness and overnight Body Battery are parsed on every
  sync, and the migration that added the columns filled them for the whole
  history from `raw_json` with plain SQL — no Garmin requests. A test runs
  both paths on the same response and checks they agree.
- **A coach turn never ends silent.** Building a week can take many tool
  rounds; if the loop runs out of rounds or of output, one more call with
  tools switched off makes the coach say what it did.
- **The coach never writes Garmin JSON.** It writes a small schema of our
  own (`services/workout_schema.py`, Pydantic), validated per sport: a
  1:30/km pace, heart-rate zone 7 or an exercise missing from Garmin's
  1,527-entry catalog comes back to the coach as an error to fix, with the
  closest catalog names. Pure converters turn it into Garmin's JSON
  (`workout_garmin.py`) or trainer files (`workout_files.py`). Every Garmin
  write runs in the worker, keeps what it sent in `workout.sent_json`, and
  is open per sport: the owner (`ADMIN_CHAT_ID`) can always send, everyone
  else only for sports listed in `WORKOUT_UPLOAD_SPORTS` - each added after
  its workouts looked right on the owner's own watch.
  `tools/capture_workout_fixtures.py` saves Garmin's own JSON for workouts
  made in Garmin Connect, and the tests then check that ours has the same
  shape.
- **What was done is the truth; the plan is kept beside it.** Every performed
  workout gets one `workout_result` row: the approved workout it fulfilled
  (Garmin's own workout id, then the same day, then up to two days away) or
  none, the plan as it stood *when the workout started*, and a verdict.
  `workout_match.py` and `workout_check.py` are pure functions, so the same
  numbers always give the same answer and the AI only explains it. Load and
  volume are computed from `activity` alone. A missing measurement is
  *unknown*, never *not met*. Every change to a planned workout, from the
  bot, the website or the coach, is a row in `workout_change`. Results are
  recorded for everyone and shown to the owner only until
  `WORKOUT_CHECKS_OPEN=true`.
- **Anomaly rules are pure functions.** `services/anomaly_rules.py` takes
  numbers and returns *firing*, *clear* or *unknown* — no database, no
  clock — and every threshold is in `config.py`. *Unknown* is not *clear*:
  a night without the watch must not end an episode and let it be announced
  again. The baseline is the 28 days *before* the days being judged, stored
  in `metric_baseline`; episodes live in `metric_alert`, where a partial
  unique index allows only one open episode per rule. A rule that returns
  within three days continues its old episode, so a metric hovering at the
  line is announced once. "Easy" runs are the athlete's slower-than-median
  ones, and drift is measured in metres per heartbeat — we store no HR
  zones, and a ratio against their own runs needs none.
- **Garmin throttling pauses everyone.** All requests leave from one IP, so
  when Garmin rate-limits one user's check a Redis switch
  (`garmin-throttled`, 30 min) stops every user's upload check until it
  expires. `WATCH_POLL_ENABLED=false` turns the 30-minute check off; the
  post-workout message then waits for the next scheduled sync.
- **AI work has its own queue.** Summaries and coach messages run on the
  `coach` queue in a separate `worker_coach` container; syncs never wait
  behind them. A question asked on the website goes to a third queue,
  `chat`, whose `worker_chat` container answers many people at once on
  threads. That work counts toward each user's own monthly cost limit.
- **Time: Israel for the calendar, UTC for bookkeeping.** "Today", reminder
  and summary hours, and a workout's `start_time` (Garmin's local wall
  clock) are Israel time. `created_at`, `last_sync_at` and every other
  "when did this happen" column are UTC, and every DB connection is pinned
  to UTC. All of it goes through `app/core/clock.py`; a test fails the build
  if anything calls `date.today()` or `datetime.now()` directly.
- **`garminconnect` is imported in exactly one module.** It is an unofficial
  client; when Garmin changes something, one file needs fixing.

## Status

Deployed and running. The website is paused — its endpoints still work and
are gated, so it can be resumed without rebuilding authentication.
