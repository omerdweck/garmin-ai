import { useCallback, useEffect, useState, type ReactNode } from "react";
import { Chart, type Palette } from "../charts/Chart";
import type { ChartOption } from "../charts/echarts";
import { dayLine, SLEEP_STAGES, type Point } from "../charts/healthCharts";
import type { ExplainKey } from "../explanations";
import { g } from "../gender";
import { useCountUp } from "../hooks/useCountUp";
import { useWide } from "../hooks/useWide";
import { getLatestDay, useHealthDay, type Day, type Night, type TimePoint, type Totals } from "../hooks/useHealthDay";
import { Card, ChartPlaceholder, EmptyState } from "./ui";
import { Icon, type IconName } from "./icons";
import { Vo2Card } from "./Vo2Card";
import { Hypnogram } from "./marks";

const hhmm = (ms: number) => new Date(ms).toLocaleTimeString("he-IL", { hour: "2-digit", minute: "2-digit" });
const n = (v: number | null) => (v === null ? "—" : Math.round(v).toLocaleString("he-IL"));
const hours = (minutes: number) => `${Math.floor(minutes / 60)}:${String(minutes % 60).padStart(2, "0")}`;

const QUALIFIER: Record<string, string> = { EXCELLENT: "מצוין", GOOD: "טוב", FAIR: "סביר", POOR: "חלש" };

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

function TotalsCard({ s, caption }: { s: Totals; caption?: string }) {
  const goal = s.steps !== null && s.step_goal ? `${Math.round((s.steps / s.step_goal) * 100)}% מהיעד (${n(s.step_goal)})` : undefined;
  return (
    <Card id="day-totals" title="סיכום היום" icon="calendarCheck" caption={caption}>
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
  const wide = useWide();
  if (!night) {
    return <Card id="day-sleep" title="הלילה" icon="moon" className="d7"><EmptyState icon="moon" text="לא נרשמה שינה בלילה שלפני היום הזה." /></Card>;
  }
  const slept = `${hours(night.minutes)} שעות`;
  return (
    <Card
      id="day-sleep" title="הלילה" icon="moon" className="d7" explain="night"
      caption={night.bed && night.wake ? `${g("ישנת", "ישנת", "שינה של")} ${slept}, מ־${night.bed} עד ${night.wake}` : `${g("ישנת", "ישנת", "שינה של")} ${slept}`}
      read={night.score !== null && (
        <><b><bdi dir="ltr"><span className="num">{night.score}</span> <small>/100</small></bdi></b><span className="sub">{night.qualifier ? `ציון ${QUALIFIER[night.qualifier] ?? ""}` : "ציון השינה"}</span></>
      )}
    >
      {night.timeline?.length ? (
        <Hypnogram segments={night.timeline} laneHeight={wide ? Math.max(20, Math.min(34, 20 + (window.innerHeight - 720) / 12)) : undefined} onHover={setReading} />
      ) : (
        <div className="stage-bar" dir="ltr" role="img" aria-label="שלבי השינה">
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

function CurveCard({ id, title, icon, caption, explain, note, chart, points, unit, rest, restLabel, wide, height = 170, span = 6 }: {
  id: string; title: string; icon: IconName; caption?: string; explain: ExplainKey; note?: ReactNode; chart: (p: Palette) => ChartOption;
  points: TimePoint[]; unit: string; rest: number | null; restLabel: string; wide?: boolean; height?: number; span?: 4 | 6;
}) {
  const [at, setAt] = useState<number | null>(null);
  const fill = useWide();
  const near = at === null ? null : points.reduce<TimePoint | null>((best, pt) => (!best || Math.abs(pt[0] - at) < Math.abs(best[0] - at) ? pt : best), null);
  // Further than 20 minutes from a reading, the watch wasn't measuring.
  const hit = near && at !== null && Math.abs(near[0] - at) <= 20 * 60_000 ? near : null;
  return (
    <Card
      id={`day-${id}`} title={title} icon={icon} caption={caption} explain={explain} className={`${wide ? "m12" : "m6"} d${span}`}
      read={points.length > 0 && (
        <><b><bdi dir="ltr"><span className="num">{at === null ? n(rest) : hit ? n(hit[1]) : "—"}</span> <small>{unit}</small></bdi></b><span className="sub">{at === null ? restLabel : hhmm(hit?.[0] ?? at)}</span></>
      )}
    >
      {points.length === 0
        ? <EmptyState icon={icon} text="אין מדידות ביום הזה." />
        : <Chart build={chart} height={fill ? "fill" : height} group={GROUP} onPointer={(_, value) => setAt(value)} label={`${title} לאורך היום`} />}
      {points.length > 0 && note && <div className="chart-notes">{note}</div>}
    </Card>
  );
}

/**
 * `onLatest`: given while the tab opened on today by itself. When today has
 * nothing yet (before the morning's sync), it is told which day does.
 * `vo2max`: the last year of it, under the heart rate.
 */
export function HealthDay({ offset, vo2max, onLatest }: { offset: number; vo2max: Point[]; onLatest?: (offset: number) => void }) {
  const { day, error, loading, retry } = useHealthDay(offset);
  const wide = useWide();
  const nothing = !loading && (error !== undefined || !!day?.empty);
  useEffect(() => {
    if (!nothing || !onLatest) return;
    let live = true;
    void getLatestDay().then((latest) => live && latest && latest.offset > 0 && onLatest(latest.offset));
    return () => { live = false; };
  }, [nothing]); // eslint-disable-line react-hooks/exhaustive-deps

  const hrChart = useCallback((p: Palette) => dayLine(p, {
    points: day!.hr, start: day!.start, end: day!.end, color: p.orange, unit: "bpm", metric: "heart", restLine: day!.summary.resting_hr,
  }), [day]);
  const stressChart = useCallback((p: Palette) => dayLine(p, {
    points: day!.stress, start: day!.start, end: day!.end, color: p.orange, unit: "", metric: "avg_stress_level",
  }), [day]);
  const batteryChart = useCallback((p: Palette) => dayLine(p, {
    points: day!.battery, start: day!.start, end: day!.end, color: p.orange, unit: "/100", metric: "body_battery_high",
  }), [day]);
  const stepsChart = useCallback((p: Palette) => dayLine(p, {
    points: day!.steps, start: day!.start, end: day!.end, color: p.orange, unit: "צעדים", metric: "steps", bars: true,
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
  // One screen on a computer: with VO2max, the last row holds three, and it is the one under the heart rate.
  const vo2 = vo2max.length > 0 && <Vo2Card days={vo2max} className="m12 d4" />;
  const last = vo2 ? 4 : 6;
  const seen = offset === 0 && day.last_reading_at !== null ? hhmm(day.last_reading_at) : null;
  return (
    <div className="board" style={loading ? { opacity: 0.55 } : undefined} aria-busy={loading}>
      <SleepCard key={day.start} night={day.sleep} />
      {wide ? <div className="day-numbers d5"><Vitals day={day} /><TotalsCard s={s} caption={seen ? `השעון העביר נתונים לאחרונה ב־${seen}` : undefined} /></div> : <Vitals day={day} />}
      <CurveCard
        id="hr" title="דופק" icon="heart" wide height={200} points={day.hr} chart={hrChart} unit="bpm" rest={s.avg_hr} restLabel="ממוצע היום"
        explain="heartDay"
        note={s.resting_hr !== null && <span><i className="swatch" style={{ background: "var(--sport-swimming)", opacity: 0.6 }} />דופק המנוחה של היום: <span className="num">{s.resting_hr}</span></span>}
      />
      {!wide && vo2}
      <CurveCard
        id="battery" title="Body Battery" icon="battery" points={day.battery} chart={batteryChart} unit="/100" rest={s.battery_now} restLabel="עכשיו"
        explain="batteryDay" caption={s.battery_charged !== null && s.battery_drained !== null ? `נטען ${s.battery_charged}, נפרק ${s.battery_drained}` : undefined}
      />
      {wide && vo2}
      <CurveCard
        id="stress" title="Stress" icon="gauge" span={last} points={day.stress} chart={stressChart} unit="/100" rest={s.avg_stress} restLabel="ממוצע היום"
        explain="stress"
      />
      <CurveCard
        id="steps" title="צעדים" icon="steps" wide span={last} height={150} points={day.steps} chart={stepsChart} unit="" rest={s.steps} restLabel="היום"
        explain="stepsDay"
      />
      {!wide && <TotalsCard s={s} />}
      {!wide && seen && (
        <p className="sub">
          השעון העביר נתונים לאחרונה ב־<span className="num">{seen}</span>. מה שנמדד מאז יופיע אחרי שהוא יסתנכרן שוב עם Garmin Connect בטלפון.
        </p>
      )}
    </div>
  );
}
