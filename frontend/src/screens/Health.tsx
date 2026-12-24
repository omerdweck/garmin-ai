import { useCallback, useState, type CSSProperties } from "react";
import { Chart, type Palette } from "../charts/Chart";
import { metricLine, NOT_MEASURED, sleepStages, SLEEP_STAGES, type Band, type Point, type SleepNight, type Span } from "../charts/healthCharts";
import type { IconName } from "../components/icons";
import { HealthDay } from "../components/HealthDay";
import { HistoryBanner } from "../components/HistoryBanner";
import { RangeSelector, type DayOption } from "../components/RangeSelector";
import { Switches, useHidden } from "../components/Switches";
import { Card, ChartPlaceholder, EmptyState, PageHeader, RETRY } from "../components/ui";
import { g, useGender } from "../gender";
import { useApi } from "../hooks/useApi";
import { useBoard } from "../hooks/useBoard";
import { useWide } from "../hooks/useWide";
import { useRange } from "../range";
import "./onepage.css";

type Metric = { days: Point[]; last_week: number | null; last_week_is_total: boolean; band: Band; alerts: Span[] };
type Health = {
  start: string; end: string; days_recorded: number; since: string | null;
  metrics: Record<string, Metric>; sleep: SleepNight[]; sleep_last_week_hours: number | null; sleep_alerts: Span[];
};

// The same order as the day view: recovery first, then the day's effort. The
// caption is what makes a chart readable without knowing the metric.
type Meta = { key: string; name: string; caption: string; unit: string; icon: IconName; digits?: number };
const METRICS: Meta[] = [
  { key: "avg_hrv", icon: "pulse", name: "HRV", caption: "השונות בין פעימות בשינה. גבוה = התאוששות טובה.", unit: "ms" },
  { key: "respiration", icon: "lungs", name: "נשימה", caption: "נשימות לדקה בממוצע, בשינה.", unit: "/דק׳", digits: 1 },
  { key: "resting_heart_rate", icon: "heart", name: "דופק מנוחה", caption: "ממוצע 30 הדקות הנמוכות בכל יום. נמוך יותר = לב יעיל יותר.", unit: "bpm" },
  { key: "body_battery_high", icon: "battery", name: "שיא Body Battery", caption: "הטעינה הגבוהה ביותר בכל יום.", unit: "/100" },
  { key: "avg_stress_level", icon: "gauge", name: "Stress", caption: "ציון 0–100 של Garmin, מ־HRV בזמן מנוחה.", unit: "/100" },
  { key: "intensity_minutes", icon: "zap", name: "דקות עצימות", caption: "דקות בכל יום. עצימה גבוהה נספרת כפול. ההמלצה: 150 בשבוע.", unit: "דק׳" },
  { key: "spo2", icon: "drop", name: "SpO2", caption: "רוויית חמצן בדם בשינה.", unit: "%" },
];

const fullDate = (iso: string) => new Date(`${iso}T00:00:00`).toLocaleDateString("he-IL", { day: "numeric", month: "long", year: "numeric" });
const dayMonth = (iso: string) => new Date(`${iso}T00:00:00`).toLocaleDateString("he-IL", { day: "numeric", month: "numeric" });

/** The day `index` days after `start`: the charts put every calendar day on the axis. */
function dayAt(start: string, index: number): string {
  const d = new Date(`${start}T00:00:00`);
  d.setDate(d.getDate() + index);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

/** `span`: its columns out of 12 in the wide layout, where the charts fill their row. */
function MetricCard({ data, meta, start, end, year, span, id = `metric-${meta.key}` }: {
  data: Metric; meta: Meta; start: string; end: string; year: boolean; span?: number; id?: string;
}) {
  const build = useCallback(
    (p: Palette) => metricLine(p, { start, end, days: data.days, band: data.band, alerts: data.alerts, color: p.orange, year, unit: meta.unit }),
    [data, meta, start, end, year],
  );
  const [at, setAt] = useState<number | null>(null);
  const day = at === null ? null : dayAt(start, at);
  const value = day ? data.days.find(([d]) => d === day)?.[1] ?? null : data.last_week;
  return (
    <Card
      id={id} title={meta.name} icon={meta.icon} caption={meta.caption} className={`m6 d${span ?? 6}`}
      read={(
        <>
          {/* "/100" reads left to right; inside Hebrew it would flip to "100/". */}
          <b><bdi dir="ltr"><span className="num">{value === null ? "—" : value.toFixed(meta.digits ?? 0)}</span> <small>{meta.unit}</small></bdi></b>
          <span className="sub">{day ? `${dayMonth(day)}${value === null ? `, ${NOT_MEASURED}` : ""}` : data.last_week_is_total ? "סך השבוע שעבר" : "ממוצע השבוע שעבר"}</span>
        </>
      )}
    >
      <Chart build={build} height={span ? "fill" : 180} onPointer={setAt} label={`${meta.name} לאורך התקופה`} />
      <div className="chart-notes">
        {data.band && <span><i className="swatch" style={{ background: "var(--sport-cycling)", opacity: 0.35 }} />הנורמה שלך: <bdi dir="ltr" className="num">{data.band.low}–{data.band.high}</bdi></span>}
        {data.alerts.length > 0 && <span><i className="swatch" style={{ background: "var(--bad)" }} />התראה מהמאמן</span>}
      </div>
    </Card>
  );
}

const SCORE: Meta = { key: "sleep_score", icon: "moon", name: "ציון השינה", caption: "הציון של Garmin לכל לילה.", unit: "/100" };

function SleepCard({ data, year, fill }: { data: Health; year: boolean; fill: boolean }) {
  const [hidden, toggle] = useHidden();
  const build = useCallback((p: Palette) => sleepStages(p, data.sleep, year, data.sleep_alerts, hidden), [data, year, hidden]);
  const last = data.sleep.at(-1);
  return (
    <Card
      id="metric-sleep" title="שינה" icon="moon" className={fill ? "d7" : "m12"}
      caption={year ? "ממוצע לילה בכל שבוע, לפי שלבים." : "שעות בכל לילה, לפי שלבים."}
      read={<><b><span className="num">{data.sleep_last_week_hours ?? "—"}</span> <small>שעות</small></b><span className="sub">ממוצע השבוע שעבר</span></>}
    >
      {data.sleep.length ? (
        <>
          <Chart build={build} height={fill ? "fill" : 210} label="שעות שינה לפי שלבים" />
          <Switches items={SLEEP_STAGES} hidden={hidden} onToggle={toggle} />
        </>
      ) : (
        <EmptyState icon="moon" text="אין נתוני שינה בתקופה הזו. אם ישנים עם השעון, הלילה יופיע כאן אחרי הסנכרון של הבוקר." />
      )}
      {last?.bed && last.wake && (
        <p className="sub" style={{ marginTop: 8 }}>
          בלילה האחרון {g("נרדמת", "נרדמת", "ההירדמות הייתה")} ב־<span className="num">{last.bed}</span>, {g("קמת", "קמת", "והקימה")} ב־<span className="num">{last.wake}</span>
        </p>
      )}
    </Card>
  );
}

// How far back the day view goes; matches health_day.MAX_OFFSET on the server.
const DAY_MAX_OFFSET = 6;
const DAY_KEY = "health-day-view";
const DAY_NAMES = ["א׳", "ב׳", "ג׳", "ד׳", "ה׳", "ו׳", "ש׳"];

function daysAgo(offset: number): Date {
  const d = new Date();
  d.setDate(d.getDate() - offset);
  return d;
}

function dayLabel(offset: number): string {
  const name = daysAgo(offset).toLocaleDateString("he-IL", { day: "numeric", month: "long" });
  return offset === 0 ? `היום, ${name}` : offset === 1 ? `אתמול, ${name}` : name;
}

/** The tab's own day / not-day switch, remembered like the shared range is. */
function useDayOption(): [DayOption, number, (offset: number) => void, ((offset: number) => void) | undefined] {
  const [active, setActive] = useState(() => {
    try { return localStorage.getItem(DAY_KEY) !== "0"; } catch { return true; }
  });
  const [offset, setOffset] = useState(0);
  // Until a day is chosen, today gives way to the newest day that has data.
  const [chosen, setChosen] = useState(false);
  const select = (on: boolean, at = 0) => {
    setActive(on);
    setOffset(at);
    setChosen(true);
    try { localStorage.setItem(DAY_KEY, on ? "1" : "0"); } catch { /* no storage */ }
  };
  return [{
    active,
    label: dayLabel(offset),
    canGoBack: offset < DAY_MAX_OFFSET,
    canGoForward: offset > 0,
    select: (on) => select(on),
    back: () => { setChosen(true); setOffset((o) => Math.min(o + 1, DAY_MAX_OFFSET)); },
    forward: () => { setChosen(true); setOffset((o) => Math.max(o - 1, 0)); },
  }, offset, (at) => select(true, at), chosen ? undefined : setOffset];
}

/** The last seven days as buttons, oldest first: one tap instead of six arrows. */
function Days({ active, offset, onPick }: { active: boolean; offset: number; onPick(offset: number): void }) {
  return (
    <div className="days" role="group" aria-label="בחירת יום">
      {Array.from({ length: DAY_MAX_OFFSET + 1 }, (_, i) => DAY_MAX_OFFSET - i).map((back) => {
        const d = daysAgo(back);
        return (
          <button key={back} type="button" className="day" aria-pressed={active && offset === back} onClick={() => onPick(back)}>
            <span>{DAY_NAMES[d.getDay()]}</span><b className="num">{d.getDate()}</b>
          </button>
        );
      })}
    </div>
  );
}

/** Under the sleep row: the first three metrics share a row, and the rest share the next. */
const spanOf = (i: number, count: number) => 12 / (i < 3 ? Math.min(3, count) : count - 3);

const SIDE_PHOTO = { male: "gym-m", female: "gym-f", none: "gym-n" };
const SIDE_FOCUS = { male: "50% 0%", female: "50% 60%", none: "50% 50%" };

export function Health() {
  const range = useRange();
  const gender = useGender();
  const board = useBoard("health");
  const wide = useWide();
  const [day, dayOffset, pickDay, openLatest] = useDayOption();
  const { data, error, stale } = useApi<Health>(`/api/health-metrics?kind=${range.kind}&offset=${range.offset}`, true);
  const year = range.kind === "year";
  const shown = data ? METRICS.filter((m) => data.metrics[m.key]?.days.length) : [];
  const scores: Point[] = data ? data.sleep.flatMap((n) => (n.score === null ? [] : [[n.date, n.score] as Point])) : [];

  return (
    <>
      <PageHeader
        title="בריאות"
        subtitle={data?.since
          ? <><span className="num">{data.days_recorded.toLocaleString("he-IL")}</span> ימים מתועדים, מאז {fullDate(data.since)}</>
          : "הסיכום היומי של השעון, יום אחרי יום."}
      />
      <HistoryBanner />
      <div className="health onepage">
        <section className="dates card">
          <RangeSelector day={day} />
          <Days active={day.active} offset={dayOffset} onPick={pickDay} />
          <div className="photo side-photo" aria-hidden="true"><img className="warm" src={`/photos/${SIDE_PHOTO[gender ?? "none"]}.jpg`} alt="" loading="lazy" style={{ objectPosition: SIDE_FOCUS[gender ?? "none"] }} /></div>
        </section>
        {day.active ? (
          <div className={board}>{openLatest && dayOffset > 0 && <p className="sub">היום עוד לא סונכרן, ולכן מוצג היום האחרון שיש לו נתונים: {dayLabel(dayOffset)}.</p>}<HealthDay offset={dayOffset} onLatest={openLatest} /></div>
        ) : (
          <div className={board} aria-busy={stale} style={stale ? ({ opacity: 0.55 } as CSSProperties) : undefined}>
            {!data && !error && METRICS.slice(0, 4).map((m) => <Card key={m.key} title={m.name} icon={m.icon} caption={m.caption} className="m6 d6"><ChartPlaceholder height={180} /></Card>)}
            {error && <EmptyState card icon="alert" title="הנתונים לא נטענו" text="בדרך כלל זה חולף תוך רגע." action={RETRY} />}
            {data && <SleepCard data={data} year={year} fill={wide} />}
            {data && scores.length > 0 && (
              <MetricCard
                span={wide ? 5 : undefined} meta={SCORE} start={data.start} end={data.end} year={year}
                data={{ days: scores, last_week: Math.round(scores.slice(-7).reduce((a, [, v]) => a + v, 0) / Math.min(7, scores.length)), last_week_is_total: false, band: null, alerts: data.sleep_alerts }}
              />
            )}
            {shown.map((m, i) => (
              <MetricCard key={m.key} span={wide ? spanOf(i, shown.length) : undefined} data={data!.metrics[m.key]} meta={m} start={data!.start} end={data!.end} year={year} />
            ))}
            {data && shown.length === 0 && (
              <EmptyState
                card icon="heart" title="אין מדדים בתקופה הזו"
                text="השעון מעביר אותם ל־Garmin Connect בכל סנכרון. אפשר לחזור לתקופה קודמת עם החצים."
              />
            )}
          </div>
        )}
      </div>
    </>
  );
}
