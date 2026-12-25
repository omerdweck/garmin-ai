import { useState, type ReactNode } from "react";
import type { CalorieDay } from "../api";
import { CaloriesCard } from "../components/CaloriesCard";
import { Explain } from "../components/Explain";
import { GlassSegmented } from "../components/GlassSegmented";
import { Icon, type IconName } from "../components/icons";
import { LoadGauge, type LoadBalanceData } from "../components/LoadBalance";
import { DayCurve, RingMark, Spark } from "../components/marks";
import { Rings } from "../components/Rings";
import { Reel } from "../components/Reel";
import { Sheet } from "../components/Sheet";
import { EmptyState, PageHeader, RETRY } from "../components/ui";
import type { ScaleKey } from "../charts/scales";
import type { ExplainKey } from "../explanations";
import { distance, fmt, watchTime } from "../format";
import { g } from "../gender";
import { WeekStrip, type WeekDay } from "../components/WeekStrip";
import { useApi } from "../hooks/useApi";
import { useBoard } from "../hooks/useBoard";
import { useLatestDay } from "../hooks/useHealthDay";
import { useNav } from "../nav";
import { sportOf } from "../sports";
import { tg } from "../telegram";
import "./home.css";

/*
 * The home screen is a landing page: everything that matters today, on one
 * screen without scrolling on a computer (home.css lays it out), and what is
 * behind each number one tap away - in a sheet, or in its own tab.
 */

type Ring = {
  key: string; label: string; value: number | null; as_of: string | null;
  fill: number; state: "good" | "normal" | "low" | "unknown";
  band: { mean: number; low: number; high: number } | null;
  /** The last 14 days, oldest first. */
  trend?: [string, number | null][];
};
type Block = { kind: string; seconds: number; label?: string };
type Planned = { id: number; name: string; sport: string; on_watch: boolean; blocks: Block[] };
type ActivityRings = {
  day: { steps: number; step_goal: number };
  week: {
    steps: number; step_goal: number;
    intensity_minutes: number; intensity_goal: number;
    workouts: number; workouts_goal: number;
  };
  streak_weeks: number;
};
type TodayData = {
  rings: Ring[];
  readiness_score: number | null;
  coach_line: string | null;
  alert: { rule: string; text: string; since: string; metric: string | null } | null;
  workouts: Planned[];
  today_done: { id: number; name: string; sport: string; seconds: number; meters: number | null }[];
  next_workout: { id: number; name: string; sport: string; date: string; on_watch: boolean } | null;
  week: WeekDay[];
  activity_rings: ActivityRings;
  load_balance: LoadBalanceData | null;
  readiness: ReadinessData | null;
  /** The small numbers of the last row; a missing one is not drawn. */
  more?: { fitness: number | null; fatigue: number | null; vo2_max: number | null; race: { name: string; days_left: number } | null };
};

/** The computed readiness verdict - the same snapshot the coach reads. */
type ReadinessData = {
  level: "push" | "normal" | "easy" | "rest";
  title: string;
  advice: string;
  /** Whose numbers decided: Garmin's score for today, or ours when there is none. */
  source?: "garmin" | "ours";
  reasons: string[];
  rows: { key: "load" | "hrv" | "sleep"; label: string; value: string; note: string; bad: boolean }[];
  estimated: boolean;
};

// `state` says good or bad for you, not high or low, so each signal has its
// own words: a good resting heart rate is a low one. Body Battery and sleep
// are judged on Garmin's 0-100 scale, not against the personal normal.
const STATE_WORD: Record<string, { good: string; normal: string; low: string }> = {
  body_battery: { good: "גבוה", normal: "בינוני", low: "נמוך" },
  hrv: { good: "מעל הרגיל", normal: "בטווח הרגיל", low: "מתחת לרגיל" },
  sleep: { good: "טובה", normal: "סבירה", low: "חלשה" },
  rhr: { good: "נמוך מהרגיל", normal: "בטווח הרגיל", low: "גבוה מהרגיל" },
};
const SIGNAL: Record<string, { icon: IconName; unit: string; scale: ScaleKey; explain: ExplainKey }> = {
  body_battery: { icon: "battery", unit: "/100", scale: "body_battery_high", explain: "batteryHigh" },
  hrv: { icon: "pulse", unit: "ms", scale: "avg_hrv", explain: "hrv" },
  sleep: { icon: "moon", unit: "/100", scale: "sleep_score", explain: "sleepScore" },
  rhr: { icon: "heart", unit: "bpm", scale: "resting_heart_rate", explain: "resting" },
};
// Each signal opens its own card on the health tab.
const SIGNAL_FOCUS: Record<string, string> = {
  body_battery: "metric-body_battery_high",
  hrv: "metric-avg_hrv",
  sleep: "metric-sleep",
  rhr: "metric-resting_heart_rate",
};
// The alert names the database column it watches; sleep's card has its own id.
const alertFocus = (metric: string) => (metric === "sleep_score" ? "metric-sleep" : `metric-${metric}`);
const DAY_NAMES = ["א׳", "ב׳", "ג׳", "ד׳", "ה׳", "ו׳", "ש׳"];

const isoOf = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const todayIso = () => isoOf(new Date());

/** How old a value from an earlier day is: "אתמול", "שלשום", "לפני 3 ימים". Empty for today's. */
function ageLabel(iso: string | null): string {
  if (!iso) return "";
  const days = Math.round((Date.parse(todayIso()) - Date.parse(iso)) / 86_400_000);
  if (days <= 0) return "";
  return days === 1 ? "אתמול" : days === 2 ? "שלשום" : `לפני ${days} ימים`;
}

function shortDay(iso: string): string {
  const d = new Date(`${iso}T00:00:00`);
  return `${DAY_NAMES[d.getDay()]} ${d.getDate()}.${d.getMonth() + 1}`;
}

function greeting(hour: number): string {
  if (hour < 5) return "לילה טוב";
  if (hour < 12) return "בוקר טוב";
  if (hour < 17) return "צהריים טובים";
  if (hour < 21) return "ערב טוב";
  return "לילה טוב";
}

function readinessWords(score: number): string {
  if (score >= 75) return g("מוכן לאימון קשה", "מוכנה לאימון קשה", "יום לאימון קשה");
  if (score >= 50) return "מוכנות טובה";
  if (score >= 25) return "עדיף יום קל";
  return "הגוף מבקש מנוחה";
}

// --- 1. the verdict -------------------------------------------------------------

/**
 * One answer to "what do I do today", over the athlete photo: our verdict,
 * Garmin's score, one sentence. The reasons open in a sheet. Garmin's score
 * speaks in words only when there is no verdict yet, so the screen never
 * gives two answers.
 */
function Hero({ data }: { data: TodayData }) {
  const [why, setWhy] = useState(false);
  const score = data.readiness_score;
  const r = data.readiness;
  const say = data.coach_line ?? r?.advice;
  return (
    <section className="card ready">
      <Reel />
      <div className="ready-body">
        <div className="ready-head">
          <h2 className="verdict">{r?.title ?? (score != null ? readinessWords(score) : "איך הגוף שלך היום")}</h2>
          {score != null && (
            <div className="score" role="img" aria-label={`ציון המוכנות של Garmin: ${Math.round(score)}`}>
              <RingMark value={score} /><b className="num">{Math.round(score)}</b>
            </div>
          )}
        </div>
        {say ? <p className="say">{say}</p> : <p className="sub">אחרי כמה ימים עם השעון (שינה, HRV ואימונים) יופיע כאן אם היום מתאים לאימון קשה.</p>}
        {data.alert && <AlertLine alert={data.alert} />}
        {r && <button type="button" className="why" onClick={() => setWhy(true)}>מה עומד מאחורי זה <Icon name="chevronLeft" size={17} stroke={2.2} /></button>}
      </div>
      {why && r && (
        <Sheet title={r.title} sub={r.advice} narrow onClose={() => setWhy(false)}>
          <ul className="reasons">
            {score != null && <li><span>ציון המוכנות של Garmin</span><span className="num">{Math.round(score)}</span></li>}
            {r.rows.map((row) => (
              <li key={row.key} className={row.bad ? "bad" : undefined}>
                <span>{row.label}</span><span>{row.value}</span><small>{row.note}</small>
              </li>
            ))}
          </ul>
          {data.load_balance && <LoadGauge data={data.load_balance} />}
          <p className="sub">{r.source === "garmin"
            ? "ההמלצה נקבעת לפי ציון המוכנות של Garmin, שמשקלל שינה, זמן התאוששות, HRV, עומס וסטרס. השורות כאן הן ההקשר."
            : "אין עדיין ציון מוכנות מ־Garmin להיום, ולכן ההמלצה מחושבת מהעומס, מה־HRV, מהדופק ומהשינה."}</p>
          {r.estimated && <p className="sub">חלק מהעומס מוערך.</p>}
        </Sheet>
      )}
    </section>
  );
}

/** The coach's open alert, leading to the conversation about it. In Telegram, where the chat is the bot, to the metric's own card. */
function AlertLine({ alert }: { alert: NonNullable<TodayData["alert"]> }) {
  const nav = useNav();
  const since = new Date(`${alert.since}T00:00:00`);
  return (
    <button
      type="button"
      className="alert-line"
      onClick={() => {
        if (!tg) nav.openCoach(`${alert.text}, מאז ${since.getDate()}.${since.getMonth() + 1}`);
        else if (alert.metric) nav.openTab("health", alertFocus(alert.metric));
        else nav.openTab("workouts");
      }}
    >
      <Icon name="alert" size={19} stroke={2} />
      <span><b>התראה:</b> {alert.text}</span>
      <Icon name="chevronLeft" size={17} />
    </button>
  );
}

// --- 2. the activity rings ------------------------------------------------------

type Mode = "day" | "week";

/** The one line under the rings: the nearest goal still open, in words. */
function nudge(rings: ActivityRings, mode: Mode): string {
  const steps = mode === "day" ? rings.day : rings.week;
  const { intensity_minutes, intensity_goal, workouts, workouts_goal } = rings.week;
  const left = [
    { p: steps.steps / steps.step_goal, text: `עוד ${fmt(steps.step_goal - steps.steps)} צעדים ליעד${mode === "week" ? " השבועי" : ""}` },
    { p: intensity_minutes / intensity_goal, text: `עוד ${fmt(intensity_goal - intensity_minutes)} דקות עצימות השבוע` },
    { p: workouts / workouts_goal, text: workouts_goal - workouts === 1 ? "עוד אימון אחד ליעד השבועי" : `עוד ${workouts_goal - workouts} אימונים ליעד השבועי` },
  ].filter((r) => r.p < 1);
  if (left.length === 0) return "כל הטבעות סגורות. כל הכבוד!";
  return left.reduce((a, b) => (b.p > a.p ? b : a)).text;
}

function RingsCard({ rings }: { rings: ActivityRings }) {
  const nav = useNav();
  const [mode, setMode] = useState<Mode>("day");
  const steps = mode === "day" ? rings.day : rings.week;
  // From the outer ring in.
  const rows = [
    { key: "steps", label: mode === "day" ? "צעדים היום" : "צעדים השבוע", value: steps.steps, goal: steps.step_goal },
    { key: "intensity", label: "דקות עצימות השבוע", value: rings.week.intensity_minutes, goal: rings.week.intensity_goal },
    { key: "workouts", label: "אימונים השבוע", value: rings.week.workouts, goal: rings.week.workouts_goal },
  ];
  return (
    <section className="card home-rings">
      <div className="ch has-explain">
        <button type="button" className="open" onClick={() => nav.openTab("goals", "goals-week")}>
          <Icon name="target" size={19} />הטבעות שלי<Icon name="chevronLeft" size={16} />
        </button>
        <GlassSegmented<Mode>
          size="sm" label="צעדים של היום או של השבוע" value={mode} onChange={setMode}
          options={[{ key: "day", label: "היום" }, { key: "week", label: "השבוע" }]}
        />
        <Explain of="goals" />
      </div>
      <div className="rings-body">
        <Rings rings={rows.map((r) => ({ key: r.key, label: r.label, progress: r.goal > 0 ? r.value / r.goal : 0 }))} />
        <ul className="rings-legend">
          {rows.map((r) => (
            <li key={r.key} className={`ring-${r.key}`}>
              <span>{r.label}</span>
              <span><b className="num">{fmt(r.value)}</b> מתוך <span className="num">{fmt(r.goal)}</span></span>
            </li>
          ))}
        </ul>
      </div>
      <p className="rings-foot">
        <span>{nudge(rings, mode)}</span>
        {rings.streak_weeks > 0 && (
          <span className="icon-inline streak"><Icon name="flame" size={16} stroke={2} />{rings.streak_weeks === 1 ? "שבוע ראשון ברצף" : <span><b className="num">{rings.streak_weeks}</b> שבועות ברצף</span>}</span>
        )}
      </p>
    </section>
  );
}

// --- 3. heart rate through the day --------------------------------------------------

function HeartDay() {
  const nav = useNav();
  const { day, loading } = useLatestDay();
  const [at, setAt] = useState<number | null>(null);
  const points = day?.hr ?? [];
  const last = points[points.length - 1];
  const near = at === null || !points.length ? null : points.reduce((best, p) => (Math.abs(p[0] - at) < Math.abs(best[0] - at) ? p : best));
  const hit = near && at !== null && Math.abs(near[0] - at) <= 20 * 60_000 ? near : null;
  const time = (ms: number) => new Date(ms).toLocaleTimeString("he-IL", { hour: "2-digit", minute: "2-digit" });
  const when = !day || day.offset === 0 ? "היום" : new Date(day.start).toLocaleDateString("he-IL", { weekday: "long", day: "numeric", month: "numeric" });
  return (
    <section className="card heart-day">
      <div className="ch has-explain">
        <Explain of="heartDay" />
        <button type="button" className="open" onClick={() => nav.openTab("health", "day-hr")}>
          <Icon name="heart" size={19} />דופק, {when}<Icon name="chevronLeft" size={16} />
        </button>
        {last && (
          <div className="read">
            <b><bdi dir="ltr"><span className="num">{at === null ? last[1] : hit ? hit[1] : "—"}</span> <small>bpm</small></bdi></b>
            <span className="sub">{at === null ? time(last[0]) : hit ? time(hit[0]) : `${time(at)}, לא נמדד`}</span>
          </div>
        )}
      </div>
      {day && last
        ? <DayCurve points={points} start={day.start} end={day.end} label={`הדופק לאורך היום, ${when}`} onHover={setAt} />
        : loading ? <div className="skeleton fill" /> : <p className="sub">הדופק יופיע כאן אחרי שהשעון יסתנכרן עם Garmin Connect.</p>}
    </section>
  );
}

// --- 4. today's workout and the week ---------------------------------------------

// Intensity strip: taller and brighter for harder blocks.
const BLOCK_STYLE: Record<string, { h: number; color: string }> = {
  warmup: { h: 40, color: "var(--zone-2)" },
  interval: { h: 100, color: "var(--zone-4)" },
  recovery: { h: 30, color: "var(--zone-1)" },
  rest: { h: 18, color: "var(--zone-1)" },
  cooldown: { h: 40, color: "var(--zone-2)" },
  other: { h: 55, color: "var(--zone-3)" },
};

function Row({ icon, title, sub, action }: { icon: IconName; title: string; sub: ReactNode; action?: ReactNode }) {
  return (
    <div className="plan-row">
      <div>
        <h2 className="icon-inline"><Icon name={icon} size={21} />{title}</h2>
        <p className="sub">{sub}</p>
      </div>
      {action}
    </div>
  );
}

function PlannedWorkout({ workout }: { workout: Planned }) {
  const sport = sportOf(workout.sport);
  const total = workout.blocks.reduce((a, b) => a + b.seconds, 0);
  return (
    <>
      <Row
        icon={sport.icon} title={workout.name}
        sub={<>{sport.label}{total > 0 && <>, כ־<span className="num">{Math.round(total / 60)}</span> דקות</>}</>}
        action={(
          <span className="pill icon-inline"><Icon name="watch" size={15} stroke={2} />{workout.on_watch ? "נמצא בשעון" : "עוד לא בשעון"}</span>
        )}
      />
      {total > 0 && (
        <div className="blocks" dir="ltr" aria-hidden="true">
          {workout.blocks.map((b, i) => {
            const style = BLOCK_STYLE[b.kind] ?? BLOCK_STYLE.other;
            return <span key={i} style={{ flex: b.seconds, height: `${style.h}%`, background: style.color }} />;
          })}
        </div>
      )}
    </>
  );
}

function DoneWorkout({ done }: { done: TodayData["today_done"][number] }) {
  const nav = useNav();
  const sport = sportOf(done.sport);
  // Each part isolated on its own: "6.00 ק״מ" mixes directions, and joined into one run the bidi algorithm reorders it.
  const result = [done.meters ? distance(done.meters, done.sport) : null, done.seconds ? watchTime(done.seconds) : null]
    .filter((x): x is string => Boolean(x));
  return (
    <Row
      icon="check" title={done.name || sport.label}
      sub={<>{sport.label}{result.map((r) => <span key={r}> · <bdi>{r}</bdi></span>)}</>}
      action={<button type="button" className="btn primary" onClick={() => nav.openActivity(done.id)}>לסיכום האימון</button>}
    />
  );
}

function NextWorkout({ next }: { next: NonNullable<TodayData["next_workout"]> }) {
  const sport = sportOf(next.sport);
  const day = new Date(`${next.date}T00:00:00`);
  const tomorrow = new Date();
  tomorrow.setDate(tomorrow.getDate() + 1);
  const when = isoOf(day) === isoOf(tomorrow) ? "מחר" : day.toLocaleDateString("he-IL", { weekday: "long" });
  return <Row icon={sport.icon} title={next.name} sub={<>האימון הבא, {when}{next.on_watch ? ". נמצא בשעון" : ""}</>} />;
}

function TodayWorkout({ data }: { data: TodayData }) {
  // Done beats planned: once today's workout is in, the card says so.
  const title = data.today_done.length > 0 || data.workouts.length > 0 ? "האימון של היום" : "אין אימון היום";
  return (
    <section className="card plan">
      <p className="ct"><Icon name="calendar" size={19} />{title}</p>
      {data.today_done.length > 0
        ? data.today_done.map((d) => <DoneWorkout key={d.id} done={d} />)
        : data.workouts.map((w, i) => <PlannedWorkout key={i} workout={w} />)}
      {data.today_done.length === 0 && data.workouts.length === 0 && (
        data.next_workout ? <NextWorkout next={data.next_workout} /> : <p className="sub">אין אימון מתוכנן. אפשר לבנות אחד עם המאמן.</p>
      )}
      <WeekStrip week={data.week} />
    </section>
  );
}

// --- 5. the signals ----------------------------------------------------------------

function Signal({ ring }: { ring: Ring }) {
  const nav = useNav();
  const [at, setAt] = useState<number | null>(null);
  const meta = SIGNAL[ring.key];
  const trend = ring.trend ?? [];
  const point = at === null ? null : trend[at];
  const age = ring.value === null ? "" : ageLabel(ring.as_of);
  const word = ring.state === "unknown" ? "אין נתון" : STATE_WORD[ring.key]?.[ring.state];
  const value = point ? point[1] : ring.value;
  return (
    <section className="card metric-tile">
      <Explain of={meta.explain} />
      <button type="button" className="open" onClick={() => nav.openTab("health", SIGNAL_FOCUS[ring.key])}>
        <Icon name={meta.icon} size={20} />{ring.label}
      </button>
      <div className="big"><bdi dir="ltr"><span className="num">{value ?? "—"}</span> <small>{meta.unit}</small></bdi></div>
      <span className={`state${!point && ring.state === "low" ? " low" : ""}`}>{point ? `${shortDay(point[0])}${point[1] === null ? ", לא נמדד" : ""}` : [word, age].filter(Boolean).join(", ")}</span>
      {trend.some(([, v]) => v !== null) && <Spark metric={meta.scale} values={trend.map(([, v]) => v)} label={`${ring.label}, 14 הימים האחרונים`} onHover={setAt} />}
    </section>
  );
}

// --- 6. a few more numbers ------------------------------------------------------------

function More({ data }: { data: TodayData }) {
  const nav = useNav();
  const [eating, setEating] = useState(false);
  const { data: food } = useApi<CalorieDay>("/api/calories");
  const m = data.more;
  const cells: { icon: IconName; label: string; value: ReactNode; sub: ReactNode; go(): void }[] = [];
  if (m?.fitness != null && m.fatigue != null) {
    cells.push({
      icon: "pulse", label: "כושר ועייפות", go: () => nav.openTab("workouts", "workouts-form"),
      value: <bdi dir="ltr" className="num">{Math.round(m.fitness)} / {Math.round(m.fatigue)}</bdi>, sub: data.load_balance?.word ?? "",
    });
  }
  if (m?.vo2_max != null) cells.push({ icon: "lungs", label: "VO2max", go: () => nav.openTab("health", "health-vo2"), value: <span className="num">{Math.round(m.vo2_max * 10) / 10}</span>, sub: "לפי Garmin" });
  if (m?.race) {
    const days = m.race.days_left;
    cells.push({ icon: "trophy", label: "התחרות הבאה", go: () => nav.openTab("goals"), value: days === 0 ? "היום" : days === 1 ? "מחר" : <><span className="num">{days}</span> <small>ימים</small></>, sub: m.race.name });
  }
  if (food) {
    cells.push({
      icon: "food", label: "קלוריות", go: () => setEating(true),
      value: food.tracking ? <span className="num">{fmt(food.consumed)}</span> : <small>המעקב כבוי</small>,
      sub: food.tracking ? <>מתוך <span className="num">{fmt(food.target)}</span></> : "לחיצה כדי להתחיל",
    });
  }
  return (
    <section className="card more-numbers" aria-label="נתונים נוספים">
      {cells.map((c) => (
        <button key={c.label} type="button" onClick={c.go}>
          <span className="more-label"><Icon name={c.icon} size={17} />{c.label}</span>
          <b>{c.value}</b>
          <span className="sub">{c.sub}</span>
        </button>
      ))}
      {eating && <Sheet title="קלוריות" narrow onClose={() => setEating(false)}><CaloriesCard /></Sheet>}
    </section>
  );
}

// --- the screen -------------------------------------------------------------------

export function Today({ name }: { name: string }) {
  const { data, error } = useApi<TodayData>("/api/today");
  const board = useBoard("today");
  const now = new Date();
  const date = now.toLocaleDateString("he-IL", { weekday: "long", day: "numeric", month: "long" });

  return (
    <>
      <PageHeader title={`${greeting(now.getHours())}${name ? `, ${name}` : ""}`} subtitle={date} />
      <div className={`${board} home`}>
        {error && !data && <EmptyState card icon="alert" title="הנתונים לא נטענו" text="בדרך כלל זה חולף תוך רגע." action={RETRY} />}
        {!data && !error && (
          <>
            <div className="skeleton ready" /><div className="skeleton heart-day" /><div className="skeleton home-rings" />
            <div className="skeleton tiles" /><div className="skeleton plan" /><div className="skeleton more-numbers" />
          </>
        )}
        {data && (
          <>
            <Hero data={data} />
            <HeartDay />
            <RingsCard rings={data.activity_rings} />
            <div className="tiles">{data.rings.filter((r) => SIGNAL[r.key]).map((r) => <Signal key={r.key} ring={r} />)}</div>
            <TodayWorkout data={data} />
            <More data={data} />
          </>
        )}
      </div>
    </>
  );
}
