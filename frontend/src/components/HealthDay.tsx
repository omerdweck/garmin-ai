import { useCallback, useEffect, useState, type ReactNode } from "react";
import { apiGet, LoggedOutError, waitForJob } from "../api";
import { onRefresh } from "../hooks/useApi";
import { Chart, type Palette } from "../charts/Chart";
import type { ChartOption } from "../charts/echarts";
import { dayLine, SLEEP_STAGES, type TimePoint } from "../charts/healthCharts";
import { g } from "../gender";
import { useCountUp } from "../hooks/useCountUp";
import { Card, ChartPlaceholder, EmptyState } from "./ui";
import { Icon, type IconName } from "./icons";
import { Hypnogram, type Segment } from "./marks";

type Totals = {
  steps: number | null; step_goal: number | null; distance_m: number | null;
  calories: number | null; active_calories: number | null; floors: number | null; intensity_minutes: number | null;
  avg_hr: number | null; resting_hr: number | null; min_hr: number | null; max_hr: number | null;
  avg_stress: number | null;
  battery_now: number | null; battery_high: number | null; battery_low: number | null;
  battery_charged: number; battery_drained: number;
};
type Night = {
  minutes: number; deep: number; light: number; rem: number; awake: number;
  score: number | null; qualifier: string | null; bed: string | null; wake: string | null;
  hrv: number | null; respiration: number | null;
  /** Stage by stage; empty when Garmin only sent the totals. */
  timeline: Segment[];
};
type Day = {
  start: number; end: number; now: number; empty: boolean; last_reading_at: number | null;
  summary: Totals; sleep: Night | null;
  hr: TimePoint[]; stress: TimePoint[]; battery: TimePoint[]; steps: TimePoint[];
};

type Answer = { day: Day } | { job: string };

const hhmm = (ms: number) => new Date(ms).toLocaleTimeString("he-IL", { hour: "2-digit", minute: "2-digit" });
const n = (v: number | null) => (v === null ? "—" : Math.round(v).toLocaleString("he-IL"));
const hours = (minutes: number) => `${Math.floor(minutes / 60)}:${String(minutes % 60).padStart(2, "0")}`;

const QUALIFIER: Record<string, string> = { EXCELLENT: "מצוין", GOOD: "טוב", FAIR: "סביר", POOR: "חלש" };

/**
 * One calendar day (offset 0 = today so far). The server answers at once
 * when it has the day cached; otherwise the worker fetches it from Garmin
 * and we wait on the job, the way the chat does.
 */
function useHealthDay(offset: number) {
  const [state, setState] = useState<{ day?: Day; error?: string; loading: boolean }>({ loading: true });
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let live = true;
    // The day on screen stays (dimmed) until the next one is here, so its charts move to it.
    setState((s) => ({ day: s.day, loading: true }));
    (async () => {
      try {
        const answer = await apiGet<Answer>(`/api/health-day?offset=${offset}`);
        if ("day" in answer) return live && setState({ day: answer.day, loading: false });
        const result = (await waitForJob(answer.job, 90_000)) as { ok: boolean; message?: string; day?: Day };
        if (!live) return;
        setState(result.ok && result.day ? { day: result.day, loading: false } : { error: result.message ?? "הנתונים לא נטענו.", loading: false });
      } catch (err) {
        if (err instanceof LoggedOutError) throw err;
        if (live) setState({ error: err instanceof Error && err.message ? err.message : "הנתונים לא נטענו.", loading: false });
      }
    })();
    return () => { live = false; };
  }, [offset, attempt]);
  // The sync button and pull-to-refresh reload every card through
  // refreshAll(); without this the day kept the numbers it opened with.
  // The server drops its cached copy of today when a sync starts.
  useEffect(() => onRefresh(async () => setAttempt((a) => a + 1)), []);
  return { ...state, retry: () => setAttempt((a) => a + 1) };
}

/** One labelled number. Numbers and units read left to right inside the Hebrew. */
function Stat({ label, value, unit, sub }: { label: string; value: string; unit?: string; sub?: string }) {
  return (
    <div>
      <div className="kicker">{label}</div>
      <div className="big">
        <bdi dir="ltr" className="num">{value}</bdi>
        {unit && <> <small>{unit}</small></>}
      </div>
      {sub && <div className="stat-sub">{sub}</div>}
    </div>
  );
}

function TotalsCard({ s }: { s: Totals }) {
  const goal = s.steps !== null && s.step_goal ? `${Math.round((s.steps / s.step_goal) * 100)}% מהיעד (${n(s.step_goal)})` : undefined;
  return (
    <Card id="day-totals" title="סיכום היום" icon="calendarCheck">
      <div className="pair day-totals">
        <Stat label="צעדים" value={n(s.steps)} sub={goal} />
        <Stat label="מרחק" value={s.distance_m === null ? "—" : (s.distance_m / 1000).toFixed(1)} unit="ק״מ" />
        <Stat label="קלוריות" value={n(s.calories)} sub={s.active_calories !== null ? `${n(s.active_calories)} בפעילות` : undefined} />
        <Stat label="דקות עצימות" value={n(s.intensity_minutes)} />
        {/* Only watches with a barometer count floors. */}
        {s.floors !== null && <Stat label="קומות" value={n(s.floors)} />}
        <Stat label="דופק ממוצע" value={n(s.avg_hr)} unit="bpm" sub={s.min_hr !== null && s.max_hr !== null ? `בין ${s.min_hr} ל־${s.max_hr}` : undefined} />
        <Stat label="Stress ממוצע" value={n(s.avg_stress)} />
      </div>
    </Card>
  );
}

function SleepCard({ night }: { night: Night | null }) {
  const [reading, setReading] = useState<ReactNode | null>(null);
  if (!night) {
    return <Card id="day-sleep" title="הלילה" icon="moon" className="d8"><EmptyState icon="moon" text="לא נרשמה שינה בלילה שלפני היום הזה." /></Card>;
  }
  const slept = `${hours(night.minutes)} שעות`;
  return (
    <Card
      id="day-sleep" title="הלילה" icon="moon" className="d8"
      caption={night.bed && night.wake ? `${g("ישנת", "ישנת", "שינה של")} ${slept}, מ־${night.bed} עד ${night.wake}` : `${g("ישנת", "ישנת", "שינה של")} ${slept}`}
      read={night.score !== null && (
        <><b><bdi dir="ltr"><span className="num">{night.score}</span> <small>/100</small></bdi></b><span className="sub">{night.qualifier ? `ציון ${QUALIFIER[night.qualifier] ?? ""}` : "ציון השינה"}</span></>
      )}
    >
      {night.timeline?.length ? (
        <Hypnogram segments={night.timeline} onHover={setReading} />
      ) : (
        <div className="stage-bar" role="img" aria-label="שלבי השינה">
          {SLEEP_STAGES.map((st) => (night[st.key] > 0 ? <i key={st.key} style={{ flexGrow: night[st.key], background: st.color }} /> : null))}
        </div>
      )}
      <div className="chart-notes" aria-live="polite">
        {reading ? <span>{reading}</span> : SLEEP_STAGES.map((st) => (
          <span key={st.key}><i className="swatch" style={{ background: st.color }} />{st.label} <bdi dir="ltr" className="num">{hours(night[st.key])}</bdi></span>
        ))}
      </div>
    </Card>
  );
}

function Vitals({ day }: { day: Day }) {
  const count = useCountUp<HTMLDivElement>();
  const rows: [IconName, string, number | null, string][] = [
    ["pulse", "HRV בשינה", day.sleep?.hrv ?? null, "ms"],
    ["lungs", "נשימות בשינה", day.sleep?.respiration ?? null, "לדקה"],
    ["heart", "דופק מנוחה", day.summary.resting_hr, "bpm"],
  ];
  return (
    <div className="vitals d4" ref={count}>
      {rows.map(([icon, label, value, unit]) => (
        <section key={label} className="card vital">
          <Icon name={icon} size={24} />
          <b><span className="num">{n(value)}</span> <small>{unit}</small></b>
          <span className="sub">{label}</span>
        </section>
      ))}
    </div>
  );
}

// Charts of one day move their markers together.
const GROUP = "health-day";

function CurveCard({ id, title, icon, caption, chart, points, unit, rest, restLabel, wide, height = 170 }: {
  id: string; title: string; icon: IconName; caption: string; chart: (p: Palette) => ChartOption;
  points: TimePoint[]; unit: string; rest: number | null; restLabel: string; wide?: boolean; height?: number;
}) {
  const [at, setAt] = useState<number | null>(null);
  const near = at === null ? null : points.reduce<TimePoint | null>((best, pt) => (!best || Math.abs(pt[0] - at) < Math.abs(best[0] - at) ? pt : best), null);
  // Further than 20 minutes from a reading, the watch wasn't measuring.
  const hit = near && at !== null && Math.abs(near[0] - at) <= 20 * 60_000 ? near : null;
  return (
    <Card
      id={`day-${id}`} title={title} icon={icon} caption={caption} className={wide ? "m12 d12" : "m6 d6"}
      read={points.length > 0 && (
        <><b><bdi dir="ltr"><span className="num">{at === null ? n(rest) : hit ? n(hit[1]) : "—"}</span> <small>{unit}</small></bdi></b><span className="sub">{at === null ? restLabel : hhmm(hit?.[0] ?? at)}</span></>
      )}
    >
      {points.length === 0
        ? <EmptyState icon={icon} text="אין מדידות ביום הזה." />
        : <Chart build={chart} height={height} group={GROUP} onPointer={(_, value) => setAt(value)} label={`${title} לאורך היום`} />}
    </Card>
  );
}

export function HealthDay({ offset }: { offset: number }) {
  const { day, error, loading, retry } = useHealthDay(offset);

  const hrChart = useCallback((p: Palette) => dayLine(p, {
    points: day!.hr, start: day!.start, end: day!.end, color: p.orange, unit: "bpm", restLine: day!.summary.resting_hr,
  }), [day]);
  const stressChart = useCallback((p: Palette) => dayLine(p, {
    points: day!.stress, start: day!.start, end: day!.end, color: p.orange, unit: "", max: 100,
  }), [day]);
  const batteryChart = useCallback((p: Palette) => dayLine(p, {
    points: day!.battery, start: day!.start, end: day!.end, color: p.orange, unit: "/100", max: 100,
  }), [day]);
  const stepsChart = useCallback((p: Palette) => dayLine(p, {
    points: day!.steps, start: day!.start, end: day!.end, color: p.orange, unit: "צעדים", bars: true,
  }), [day]);

  if (loading && !day) {
    return (
      <>
        <p className="sub">מביא את היום מ־Garmin…</p>
        {["הלילה", "דופק", "Body Battery"].map((t) => <Card key={t} title={t}><ChartPlaceholder height={170} /></Card>)}
      </>
    );
  }
  if (error || !day) {
    return <EmptyState card icon="alert" title="הנתונים לא נטענו" text={error ?? "בדרך כלל זה חולף תוך רגע."} action={{ label: "לנסות שוב", run: retry }} />;
  }
  if (day.empty) {
    return (
      <EmptyState
        card icon="heart" title="אין נתונים ביום הזה"
        text="השעון מעביר אותם ל־Garmin Connect בכל סנכרון. אם השעון היה על היד, כדאי לפתוח את Garmin Connect בטלפון ולנסות שוב."
      />
    );
  }

  const s = day.summary;
  return (
    <div className="board" style={loading ? { opacity: 0.55 } : undefined} aria-busy={loading}>
      <SleepCard key={day.start} night={day.sleep} />
      <Vitals day={day} />
      <CurveCard
        id="hr" title="דופק" icon="heart" wide height={200} points={day.hr} chart={hrChart} unit="bpm" rest={s.avg_hr} restLabel="ממוצע היום"
        caption="ממוצע של כל 5 דקות. הקו הבהיר: דופק המנוחה של היום."
      />
      <CurveCard
        id="battery" title="Body Battery" icon="battery" points={day.battery} chart={batteryChart} unit="/100" rest={s.battery_now} restLabel="עכשיו"
        caption={`נטען ${s.battery_charged}, נפרק ${s.battery_drained}.`}
      />
      <CurveCard
        id="stress" title="Stress" icon="gauge" points={day.stress} chart={stressChart} unit="/100" rest={s.avg_stress} restLabel="ממוצע היום"
        caption="עד 25 מנוחה, מעל 75 גבוה."
      />
      <CurveCard
        id="steps" title="צעדים" icon="steps" wide height={150} points={day.steps} chart={stepsChart} unit="" rest={s.steps} restLabel="היום"
        caption="כל עמודה היא רבע שעה."
      />
      <TotalsCard s={s} />
      {offset === 0 && day.last_reading_at !== null && (
        <p className="sub">
          השעון העביר נתונים לאחרונה ב־<span className="num">{hhmm(day.last_reading_at)}</span>. מה שנמדד מאז יופיע אחרי שהוא יסתנכרן שוב עם Garmin Connect בטלפון.
        </p>
      )}
    </div>
  );
}
