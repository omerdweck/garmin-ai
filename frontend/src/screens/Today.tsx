import { useState, type ReactNode } from "react";
import { CaloriesCard } from "../components/CaloriesCard";
import { Icon, type IconName } from "../components/icons";
import { LoadGauge, type LoadBalanceData } from "../components/LoadBalance";
import { Arc, RingMark, Spark } from "../components/marks";
import { Reel } from "../components/Reel";
import { EmptyState, PageHeader, RETRY } from "../components/ui";
import { distance, fmt, watchTime } from "../format";
import { g } from "../gender";
import { WeekStrip, type WeekDay } from "../components/WeekStrip";
import { useApi } from "../hooks/useApi";
import { useBoard } from "../hooks/useBoard";
import { useCountUp } from "../hooks/useCountUp";
import { useNav } from "../nav";
import { sportOf } from "../sports";
import "./home.css";

/*
 * The home screen, top to bottom: what to do today and why (the verdict, over
 * a photo), how the goals stand (three gauges), today's workout and the week,
 * the four signals with their last two weeks, and calories.
 */

type Ring = {
  key: string; label: string; value: number | null; as_of: string | null;
  fill: number; state: "good" | "normal" | "low" | "unknown";
  band: { mean: number; low: number; high: number } | null;
  /** The last 14 days, oldest first. */
  trend?: [string, number | null][];
};
type Block = { kind: string; seconds: number; label?: string };
type Planned = { name: string; sport: string; on_watch: boolean; blocks: Block[] };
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
  next_workout: { name: string; sport: string; date: string; on_watch: boolean } | null;
  week: WeekDay[];
  activity_rings: ActivityRings;
  load_balance: LoadBalanceData | null;
  readiness: ReadinessData | null;
};

/** The computed readiness verdict - the same snapshot the coach reads. */
type ReadinessData = {
  level: "push" | "normal" | "easy" | "rest";
  title: string;
  advice: string;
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
const SIGNAL: Record<string, { icon: IconName; unit: string }> = {
  body_battery: { icon: "battery", unit: "/100" },
  hrv: { icon: "pulse", unit: "ms" },
  sleep: { icon: "moon", unit: "/100" },
  rhr: { icon: "heart", unit: "bpm" },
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
  if (score >= 25) return "יום מתון";
  return "יום התאוששות";
}

// --- 1. the verdict -------------------------------------------------------------

/**
 * One answer to "what do I do today", over the athlete photo: our verdict,
 * Garmin's score beside it, the coach's sentence, an open alert, and the
 * reasons, folded. Garmin's score speaks in words only when there is no
 * verdict yet, so the screen never gives two answers.
 */
function Hero({ data }: { data: TodayData }) {
  const [open, setOpen] = useState(false);
  const score = data.readiness_score;
  const r = data.readiness;
  const say = data.coach_line ?? r?.advice;
  return (
    <section className="card day-hero d9">
      <div className="hero-body">
        <h2 className="verdict">{r?.title ?? (score != null ? readinessWords(score) : "איך הגוף שלך היום")}</h2>
        {say && <p className="say">{say}</p>}
        {score != null && (
          <div className="score">
            <RingMark value={score} />
            <div><b className="num">{Math.round(score)}</b><p className="sub">ציון המוכנות של Garmin</p></div>
          </div>
        )}
        {data.alert && <AlertLine alert={data.alert} />}
        {r ? (
          <>
            <button type="button" className="why" aria-expanded={open} onClick={() => setOpen(!open)}>
              מה עומד מאחורי זה <Icon name="chevronDown" size={18} stroke={2.2} />
            </button>
            <div className={`fold${open ? " open" : ""}`}>
              <div>
                {r.advice !== say && <p className="sub">{r.advice}</p>}
                <ul className="reasons">
                  {r.rows.map((row) => (
                    <li key={row.key} className={row.bad ? "bad" : undefined}>
                      <span>{row.label}</span><span>{row.value}</span><small>{row.note}</small>
                    </li>
                  ))}
                </ul>
                {data.load_balance && <LoadGauge data={data.load_balance} />}
                {r.estimated && <p className="sub">חלק מהעומס מוערך.</p>}
              </div>
            </div>
          </>
        ) : (
          <p className="sub">אחרי כמה ימים עם השעון (שינה, HRV ואימונים) יופיע כאן אם היום מתאים לאימון קשה.</p>
        )}
      </div>
      <Reel />
    </section>
  );
}

/** The coach's open alert, leading to the card that shows it: the metric's, or the workouts tab for the training rules. */
function AlertLine({ alert }: { alert: NonNullable<TodayData["alert"]> }) {
  const nav = useNav();
  const since = new Date(`${alert.since}T00:00:00`);
  return (
    <button
      type="button"
      className="alert-line"
      onClick={() => (alert.metric ? nav.openTab("health", alertFocus(alert.metric)) : nav.openTab("workouts"))}
    >
      <Icon name="alert" size={19} stroke={2} />
      <span><b>התראה:</b> {alert.text}, מאז <bdi className="num">{since.getDate()}.{since.getMonth() + 1}</bdi></span>
      <Icon name="chevronLeft" size={17} />
    </button>
  );
}

// --- 2. the goals --------------------------------------------------------------

function Gauges({ rings }: { rings: ActivityRings }) {
  const nav = useNav();
  const count = useCountUp<HTMLDivElement>();
  const rows: { icon: IconName; name: string; when: string; value: number; goal: number }[] = [
    { icon: "steps", name: "צעדים", when: "היום", value: rings.day.steps, goal: rings.day.step_goal },
    { icon: "zap", name: "דקות עצימות", when: "השבוע", value: rings.week.intensity_minutes, goal: rings.week.intensity_goal },
    { icon: "calendarCheck", name: "אימונים", when: "השבוע", value: rings.week.workouts, goal: rings.week.workouts_goal },
  ];
  return (
    <div className="gauges d3" ref={count}>
      {rows.map((r) => (
        <button key={r.name} type="button" className="card gauge tappable" onClick={() => nav.openTab("goals", "goals-week")}>
          <Arc value={r.value} goal={r.goal} label={r.name} />
          <span className="t">
            <span className="ct"><Icon name={r.icon} size={18} />{r.name}</span>
            <span className="big num">{fmt(r.value)}</span>
            <span className="sub">מתוך <span className="num">{fmt(r.goal)}</span><span className="when"> {r.when}</span></span>
          </span>
        </button>
      ))}
    </div>
  );
}

// --- 3. today's workout and the week ---------------------------------------------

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
        <h2 className="icon-inline"><Icon name={icon} size={24} />{title}</h2>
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
      <div className="plan-photo photo" aria-hidden="true"><img src="/athletes/trail-n.jpg" alt="" loading="lazy" style={{ objectPosition: "16% 35%" }} /></div>
      <p className="ct"><Icon name="calendar" size={20} />{title}</p>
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

// --- 4. the signals ----------------------------------------------------------------

function Signal({ ring }: { ring: Ring }) {
  const nav = useNav();
  const [at, setAt] = useState<number | null>(null);
  const meta = SIGNAL[ring.key] ?? { icon: "pulse" as IconName, unit: "" };
  const trend = ring.trend ?? [];
  const point = at === null ? null : trend[at];
  const age = ring.value === null ? "" : ageLabel(ring.as_of);
  const word = ring.state === "unknown" ? "אין נתון" : STATE_WORD[ring.key]?.[ring.state];
  const value = point ? point[1] : ring.value;
  return (
    <section className="card metric-tile">
      <button type="button" className="open" onClick={() => nav.openTab("health", SIGNAL_FOCUS[ring.key])}>
        <Icon name={meta.icon} size={20} />{ring.label}
      </button>
      <div className="big"><bdi dir="ltr"><span className="num">{value ?? "—"}</span> <small>{meta.unit}</small></bdi></div>
      <span className={`state${!point && ring.state === "low" ? " low" : ""}`}>{point ? shortDay(point[0]) : [word, age].filter(Boolean).join(", ")}</span>
      {trend.some(([, v]) => v !== null) && <Spark values={trend.map(([, v]) => v)} label={`${ring.label}, 14 הימים האחרונים`} onHover={setAt} />}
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
            <div className="skeleton d9" style={{ height: 480 }} />
            <div className="skeleton d3" style={{ height: 170 }} />
            <div className="skeleton" style={{ height: 240 }} />
          </>
        )}
        {data && (
          <>
            <Hero data={data} />
            <Gauges rings={data.activity_rings} />
            <TodayWorkout data={data} />
            <div className="tiles">{data.rings.map((r) => <Signal key={r.key} ring={r} />)}</div>
          </>
        )}
        <CaloriesCard />
      </div>
    </>
  );
}
