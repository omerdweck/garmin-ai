import { useCallback, useEffect, useState } from "react";
import { apiGet, LoggedOutError, waitForJob } from "../api";
import { Chart, type Palette } from "../charts/Chart";
import type { ChartOption } from "../charts/echarts";
import { dayLine, type TimePoint } from "../charts/healthCharts";
import { Card, ChartPlaceholder, EmptyState } from "./ui";
import { Icon, type IconName } from "./icons";

type Day = {
  start: number; end: number; now: number; empty: boolean;
  hr: { points: TimePoint[]; latest: number | null; latest_at: number | null; min: number | null; max: number | null; resting: number | null };
  stress: { points: TimePoint[]; avg: number | null; max: number | null };
  battery: { points: TimePoint[]; latest: number | null; high: number | null; low: number | null; charged: number; drained: number };
  steps: { points: TimePoint[]; total: number };
};

type Answer = { day: Day } | { job: string };

const hhmm = (ms: number) => new Date(ms).toLocaleTimeString("he-IL", { hour: "2-digit", minute: "2-digit" });

/**
 * The last 24 hours (offset 0) or one earlier day. The server answers at
 * once when it has the day cached; otherwise the worker fetches it from
 * Garmin and we wait on the job, the way the chat does.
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
  return { ...state, retry: () => setAttempt((a) => a + 1) };
}

function Stat({ label, value, unit, sign }: { label: string; value: number | null; unit?: string; sign?: "+" | "−" }) {
  return (
    <div>
      <div className="kicker">{label}</div>
      <div className="big">
        <bdi dir="ltr" className="num">{value === null ? "—" : `${sign ?? ""}${value.toLocaleString("he-IL")}`}</bdi>
        {unit && <> <small><bdi dir="ltr">{unit}</bdi></small></>}
      </div>
    </div>
  );
}

function DayCard({ id, title, icon, color, caption, stats, chart, empty }: {
  id: string; title: string; icon: IconName; color: string; caption: string;
  stats: React.ReactNode; chart: (p: Palette) => ChartOption; empty: boolean;
}) {
  const build = useCallback(chart, [chart]);
  return (
    <section className="card" id={`day-${id}`}>
      <h2 className="card-title">
        {title}
        <span style={{ color }}><Icon name={icon} size={18} stroke={2.2} /></span>
      </h2>
      <p className="card-caption">{caption}</p>
      <div className="pair">{stats}</div>
      {empty ? <EmptyState icon={icon} text="אין מדידות בטווח הזה." /> : <Chart build={build} height={150} />}
    </section>
  );
}

const css = (p: Palette, name: string) => {
  const v = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  return v || p.accent;
};

export function HealthDay({ offset }: { offset: number }) {
  const { day, error, loading, retry } = useHealthDay(offset);

  const hrChart = useCallback((p: Palette) => dayLine(p, {
    points: day!.hr.points, start: day!.start, end: day!.end, color: p.zone5, unit: "bpm", restLine: day!.hr.resting,
  }), [day]);
  const stressChart = useCallback((p: Palette) => dayLine(p, {
    points: day!.stress.points, start: day!.start, end: day!.end, color: p.sport.other, unit: "", area: true, max: 100,
  }), [day]);
  const batteryChart = useCallback((p: Palette) => dayLine(p, {
    points: day!.battery.points, start: day!.start, end: day!.end, color: p.sport.swimming, unit: "/100", area: true, max: 100,
  }), [day]);
  const stepsChart = useCallback((p: Palette) => dayLine(p, {
    points: day!.steps.points, start: day!.start, end: day!.end, color: css(p, "--sport-walking"), unit: "צעדים", bars: true,
  }), [day]);

  if (loading) {
    return (
      <>
        <p className="stat-sub day-note">מביא את הנתונים מ־Garmin…</p>
        {["דופק", "Stress", "Body Battery"].map((t) => <Card key={t} title={t} caption=""><ChartPlaceholder height={150} /></Card>)}
      </>
    );
  }
  if (error || !day) {
    return <EmptyState card icon="alert" title="הנתונים לא נטענו" text={error ?? "בדרך כלל זה חולף תוך רגע."} action={{ label: "נסה שוב", run: retry }} />;
  }
  if (day.empty) {
    return (
      <EmptyState
        card icon="heart" title="אין מדידות ביום הזה"
        text="השעון מעביר אותן ל־Garmin Connect בכל סנכרון. אם ענדת אותו, פתח את Garmin Connect בטלפון ונסה שוב."
      />
    );
  }

  return (
    <>
      {day.hr.latest_at !== null && (
        <p className="stat-sub day-note">
          המדידה האחרונה מ־<span className="num">{hhmm(day.hr.latest_at)}</span>. מה שהשעון מדד מאז יופיע אחרי הסנכרון הבא שלו עם Garmin Connect.
        </p>
      )}
      <DayCard
        id="hr" title="דופק" icon="heart" color="var(--zone-5)" empty={!day.hr.points.length}
        caption="ממוצע של כל 5 דקות. הקו המקווקו: דופק המנוחה של היום."
        chart={hrChart}
        stats={<>
          <Stat label="אחרון" value={day.hr.latest} unit="bpm" />
          <div>
            <div className="kicker">טווח</div>
            <div className="big"><bdi dir="ltr" className="num">{day.hr.min ?? "—"}–{day.hr.max ?? "—"}</bdi></div>
          </div>
        </>}
      />
      <DayCard
        id="stress" title="Stress" icon="gauge" color="var(--sport-other)" empty={!day.stress.points.length}
        caption="0–25 מנוחה, 26–50 נמוך, 51–75 בינוני, מעל 75 גבוה. בזמן תנועה השעון לא מודד."
        chart={stressChart}
        stats={<>
          <Stat label="ממוצע" value={day.stress.avg} />
          <Stat label="שיא" value={day.stress.max} />
        </>}
      />
      <DayCard
        id="battery" title="Body Battery" icon="battery" color="var(--sport-swimming)" empty={!day.battery.points.length}
        caption="האנרגיה שלך לאורך היום: עולה במנוחה ובשינה, יורדת במאמץ ובלחץ."
        chart={batteryChart}
        stats={<>
          <Stat label="עכשיו" value={day.battery.latest} unit="/100" />
          <Stat label="נטען" value={day.battery.charged} sign="+" />
          <Stat label="נפרק" value={day.battery.drained} sign="−" />
        </>}
      />
      <DayCard
        id="steps" title="צעדים" icon="route" color="var(--sport-walking)" empty={!day.steps.points.length}
        caption="כל עמודה היא רבע שעה."
        chart={stepsChart}
        stats={<Stat label="סה״כ" value={day.steps.total} />}
      />
    </>
  );
}
