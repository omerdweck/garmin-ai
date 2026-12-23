import { useCallback, useEffect, useState } from "react";
import { apiGet, LoggedOutError, waitForJob } from "../api";
import { onRefresh } from "../hooks/useApi";
import { Chart, type Palette } from "../charts/Chart";
import type { ChartOption } from "../charts/echarts";
import { dayLine, SLEEP_STAGES, type TimePoint } from "../charts/healthCharts";
import { Card, ChartPlaceholder, EmptyState } from "./ui";
import { Icon, type IconName } from "./icons";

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
    setState({ loading: true });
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
    <section className="card day-wide" id="day-totals">
      <h2 className="card-title">
        סיכום היום
        <span style={{ color: "var(--accent)" }}><Icon name="calendarCheck" size={18} stroke={2.2} /></span>
      </h2>
      <div className="pair day-totals">
        <Stat label="צעדים" value={n(s.steps)} sub={goal} />
        <Stat label="מרחק" value={s.distance_m === null ? "—" : (s.distance_m / 1000).toFixed(1)} unit="ק״מ" />
        <Stat label="קלוריות" value={n(s.calories)} sub={s.active_calories !== null ? `${n(s.active_calories)} בפעילות` : undefined} />
        <Stat label="דקות עצימות" value={n(s.intensity_minutes)} />
        {/* Only watches with a barometer count floors. */}
        {s.floors !== null && <Stat label="קומות" value={n(s.floors)} />}
        <Stat label="דופק ממוצע" value={n(s.avg_hr)} unit="bpm" sub={s.min_hr !== null && s.max_hr !== null ? `בין ${s.min_hr} ל־${s.max_hr}` : undefined} />
        <Stat label="דופק מנוחה" value={n(s.resting_hr)} unit="bpm" />
        <Stat label="Stress ממוצע" value={n(s.avg_stress)} />
        <Stat
          label="Body Battery" value={n(s.battery_now)} unit="/100"
          sub={s.battery_high !== null && s.battery_low !== null ? `שיא ${s.battery_high}, שפל ${s.battery_low}` : undefined}
        />
      </div>
    </section>
  );
}

function SleepCard({ night }: { night: Night | null }) {
  return (
    <section className="card" id="day-sleep">
      <h2 className="card-title">
        הלילה
        <span style={{ color: "#7c9be6" }}><Icon name="moon" size={18} stroke={2.2} /></span>
      </h2>
      {night ? (
        <>
          <p className="card-caption">
            {night.bed && night.wake ? <>נרדמת ב־<span className="num">{night.bed}</span>, קמת ב־<span className="num">{night.wake}</span></> : "השינה שהסתיימה בבוקר הזה."}
          </p>
          <div className="pair">
            <Stat label="שינה" value={hours(night.minutes)} unit="שעות" />
            {night.score !== null && (
              <Stat label="ציון שינה" value={String(night.score)} unit="/100" sub={night.qualifier ? QUALIFIER[night.qualifier] : undefined} />
            )}
          </div>
          <div className="stage-bar" role="img" aria-label="שלבי השינה">
            {SLEEP_STAGES.map((st) => {
              const minutes = night[st.key];
              return minutes > 0 ? <i key={st.key} style={{ flexGrow: minutes, background: st.color }} title={`${st.label}: ${hours(minutes)}`} /> : null;
            })}
          </div>
          <div className="chart-notes">
            {SLEEP_STAGES.map((st) => (
              <span key={st.key}><i className="swatch" style={{ background: st.color }} />{st.label} <bdi dir="ltr" className="num">{hours(night[st.key])}</bdi></span>
            ))}
          </div>
        </>
      ) : (
        <EmptyState icon="moon" text="לא נרשמה שינה בלילה שלפני היום הזה." />
      )}
    </section>
  );
}

function CurveCard({ id, title, icon, color, caption, chart, empty }: {
  id: string; title: string; icon: IconName; color: string; caption: string; chart: (p: Palette) => ChartOption; empty: boolean;
}) {
  return (
    <section className="card" id={`day-${id}`}>
      <h2 className="card-title">
        {title}
        <span style={{ color }}><Icon name={icon} size={18} stroke={2.2} /></span>
      </h2>
      <p className="card-caption">{caption}</p>
      {empty ? <EmptyState icon={icon} text="אין מדידות ביום הזה." /> : <Chart build={chart} height={150} />}
    </section>
  );
}

export function HealthDay({ offset }: { offset: number }) {
  const { day, error, loading, retry } = useHealthDay(offset);

  const hrChart = useCallback((p: Palette) => dayLine(p, {
    points: day!.hr, start: day!.start, end: day!.end, color: p.zone5, unit: "bpm", restLine: day!.summary.resting_hr,
  }), [day]);
  const stressChart = useCallback((p: Palette) => dayLine(p, {
    points: day!.stress, start: day!.start, end: day!.end, color: p.sport.other, unit: "", area: true, max: 100,
  }), [day]);
  const batteryChart = useCallback((p: Palette) => dayLine(p, {
    points: day!.battery, start: day!.start, end: day!.end, color: p.sport.swimming, unit: "/100", area: true, max: 100,
  }), [day]);
  const stepsChart = useCallback((p: Palette) => dayLine(p, {
    points: day!.steps, start: day!.start, end: day!.end, color: p.sport.walking, unit: "צעדים", bars: true,
  }), [day]);

  if (loading) {
    return (
      <>
        <p className="stat-sub day-note">מביא את היום מ־Garmin…</p>
        {["סיכום היום", "הלילה", "דופק"].map((t) => <Card key={t} title={t} caption=""><ChartPlaceholder height={150} /></Card>)}
      </>
    );
  }
  if (error || !day) {
    return <EmptyState card icon="alert" title="הנתונים לא נטענו" text={error ?? "בדרך כלל זה חולף תוך רגע."} action={{ label: "נסה שוב", run: retry }} />;
  }
  if (day.empty) {
    return (
      <EmptyState
        card icon="heart" title="אין נתונים ביום הזה"
        text="השעון מעביר אותם ל־Garmin Connect בכל סנכרון. אם ענדת אותו, פתח את Garmin Connect בטלפון ונסה שוב."
      />
    );
  }

  return (
    <>
      {offset === 0 && day.last_reading_at !== null && (
        <p className="stat-sub day-note">
          השעון העביר נתונים ל־Garmin לאחרונה ב־<span className="num">{hhmm(day.last_reading_at)}</span>. מה שנמדד מאז יופיע אחרי שהשעון יסתנכרן שוב עם אפליקציית Garmin Connect בטלפון.
        </p>
      )}
      <TotalsCard s={day.summary} />
      <SleepCard night={day.sleep} />
      <CurveCard
        id="hr" title="דופק" icon="heart" color="var(--zone-5)" empty={!day.hr.length} chart={hrChart}
        caption="ממוצע של כל 5 דקות. הקו המקווקו: דופק המנוחה של היום."
      />
      <CurveCard
        id="stress" title="Stress" icon="gauge" color="var(--sport-other)" empty={!day.stress.length} chart={stressChart}
        caption="0–25 מנוחה, 26–50 נמוך, 51–75 בינוני, מעל 75 גבוה. בזמן תנועה השעון לא מודד."
      />
      <CurveCard
        id="battery" title="Body Battery" icon="battery" color="var(--sport-swimming)" empty={!day.battery.length} chart={batteryChart}
        caption={`עולה במנוחה ובשינה, יורדת במאמץ ובלחץ. היום: נטען ${day.summary.battery_charged}, נפרק ${day.summary.battery_drained}.`}
      />
      <CurveCard
        id="steps" title="צעדים" icon="route" color="var(--sport-walking)" empty={!day.steps.length} chart={stepsChart}
        caption="כל עמודה היא רבע שעה."
      />
    </>
  );
}
