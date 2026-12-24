import { useCallback, useEffect, useRef, useState, type CSSProperties } from "react";
import { Chart, type Palette } from "../charts/Chart";
import {
  fitnessFatigue,
  form,
  hoursBySport,
  yearCalendar,
  type CalendarDay,
  type HoursBucket,
  type LoadDay,
} from "../charts/workoutCharts";
import { ActivityList, type ActivityRow } from "../components/ActivityList";
import { GlassSegmented } from "../components/GlassSegmented";
import { HistoryBanner } from "../components/HistoryBanner";
import { Icon, type IconName } from "../components/icons";
import { ManualEntry } from "../components/ManualEntry";
import { MuscleMap, type MuscleSummary } from "../components/MuscleMap";
import { MonthMuscles } from "../components/MuscleSheet";
import { RangeSelector } from "../components/RangeSelector";
import { ScheduleCard } from "../components/ScheduleCard";
import { WeekCard } from "../components/WeekCard";
import { Switches, useHidden } from "../components/Switches";
import { Card, ChartPlaceholder, EmptyState, PageHeader, RETRY, type Delta } from "../components/ui";
import { distance, fmt, watchTime, when } from "../format";
import { Explain } from "../components/Explain";
import { useApi } from "../hooks/useApi";
import { useBoard } from "../hooks/useBoard";
import { useCountUp } from "../hooks/useCountUp";
import { useWide } from "../hooks/useWide";
import { useNav } from "../nav";
import { useRange } from "../range";
import { SPORTS, sportOf } from "../sports";
import "./onepage.css";

/*
 * On a phone, top to bottom: the week, the load, the list, and the year. On a
 * computer the period's totals and hours join them, and everything is one screen.
 */

type Totals = { workouts: number; distance_km: number; hours: number; elevation_m: number };
type Summary = { totals: Totals; previous: Totals; bucket: string; hours_by_sport: HoursBucket[] };
type Load = { days: LoadDay[] };
type Calendar = { start: string; end: string; days: CalendarDay[] };

const PREVIOUS: Record<string, string> = { week: "מהשבוע הקודם", month: "מהחודש הקודם", year: "מהשנה הקודמת" };

/** "12% יותר מהשבוע הקודם", or nothing when there's no previous period to compare with. */
function change(now: number, before: number, kind: string): Delta | undefined {
  if (!before) return undefined;
  const pct = Math.round(((now - before) / before) * 100);
  if (pct === 0) return { text: `ללא שינוי ${PREVIOUS[kind]}`, dir: "flat" };
  return { text: `${Math.abs(pct)}% ${pct > 0 ? "יותר" : "פחות"} ${PREVIOUS[kind]}`, dir: pct > 0 ? "up" : "down" };
}

// --- the last workout -------------------------------------------------------------

function LastWorkout() {
  const nav = useNav();
  const { data } = useApi<{ activities: ActivityRow[] }>("/api/activities?limit=1");
  const last = data?.activities[0];
  if (data && !last) return null; // the list below explains an empty history
  const sport = last && sportOf(last.sport);
  return (
    <Card
      title="האימון האחרון" icon={sport?.icon ?? "watch"} caption={last ? `${last.name || sport!.label}, ${when(last.start)}` : undefined}
      read={last && <button type="button" className="btn" onClick={() => nav.openActivity(last.id)}>לסיכום האימון</button>}
    >
      {!last || !sport ? <div className="skeleton" style={{ height: 120 }} /> : (
        <>
          <div className="numbers four">
            {last.meters > 0 && <Num label="מרחק" value={distance(last.meters, last.sport)} />}
            <Num label="זמן" value={watchTime(last.seconds)} />
            {last.avg_hr && <Num label="דופק ממוצע" value={String(last.avg_hr)} unit="bpm" />}
          </div>
          {last.sport === "strength" && !last.manual && <LastMuscles id={last.id} />}
        </>
      )}
    </Card>
  );
}

function Num({ label, value, unit }: { label: string; value: string; unit?: string }) {
  return (
    <div className="glass-tile">
      <div className="big"><bdi className="num" dir={/^-?\d+$/.test(value) ? "ltr" : "auto"}>{value}</bdi>{unit && <> <small>{unit}</small></>}</div>
      <div className="sub">{label}</div>
    </div>
  );
}

function LastMuscles({ id }: { id: number }) {
  const { data } = useApi<{ muscles: MuscleSummary | null }>(`/api/activities/${id}`);
  if (!data) return <div className="skeleton" style={{ height: 260, marginTop: 14 }} />;
  if (!data.muscles?.muscles.length) return <p className="sub" style={{ marginTop: 12 }}>Garmin לא זיהתה תרגילים באימון הזה, ולכן אין לו מפת שרירים.</p>;
  return <div style={{ marginTop: 16 }}><MuscleMap data={data.muscles} /></div>;
}

// --- fitness, fatigue and form -------------------------------------------------------

const LOAD_SERIES = [
  { key: "fitness", label: "כושר (Fitness)", color: "var(--sport-running)" },
  { key: "fatigue", label: "עייפות (Fatigue)", color: "var(--orange)" },
];

/** `only`: one of the two charts, filling its place (the wide layout). */
function LoadCard({ days, week, stale, only }: { days: LoadDay[] | undefined; week: boolean; stale: boolean; only?: "fitness" | "form" }) {
  const [hidden, toggle] = useHidden();
  const [at, setAt] = useState<number | null>(null);
  const buildFitness = useCallback((p: Palette) => fitnessFatigue(p, days ?? [], hidden), [days, hidden]);
  const buildForm = useCallback((p: Palette) => form(p, days ?? []), [days]);
  const day = days?.[at ?? days.length - 1];
  const date = day && new Date(`${day.date}T00:00:00`).toLocaleDateString("he-IL", { day: "numeric", month: "numeric" });
  return (
    <Card
      id={only ? undefined : "workouts-form"} title="כושר, עייפות ו־Form" icon="pulse" explain={only === "form" ? "form" : "fitness"}
      caption={week ? "6 השבועות האחרונים" : undefined}
      read={day && only && (only === "form"
        ? <><b><bdi dir="ltr" className="num">{Math.round(day.form)}</bdi></b><span className="sub">Form {at === null ? "היום" : date}</span></>
        : <><b><bdi dir="ltr" className="num">{Math.round(day.fitness)}</bdi></b><span className="sub">כושר {at === null ? "היום" : date}, עייפות <bdi className="num">{Math.round(day.fatigue)}</bdi></span></>)}
    >
      {!days ? <ChartPlaceholder height={350} /> : !days.length ? (
        <EmptyState icon="pulse" text="עוד אין אימונים עם עומס. אימון עם דופק מהשעון יתחיל למלא את הגרף." />
      ) : (
        <div className="fill" style={stale ? { opacity: 0.55 } : undefined}>
          {!only && day && (
            <div className="numbers three load-now">
              <Num label={`כושר ${at === null ? "היום" : date}`} value={String(Math.round(day.fitness))} />
              <Num label="עייפות" value={String(Math.round(day.fatigue))} />
              <Num label="Form" value={String(Math.round(day.form))} />
            </div>
          )}
          {only !== "form" && <Chart build={buildFitness} height={only ? "fill" : 210} group="load" onPointer={setAt} label="כושר ועייפות לאורך התקופה" />}
          {only !== "form" && <Switches items={LOAD_SERIES} hidden={hidden} onToggle={toggle} />}
          {!only && <div className="ch has-explain form-head"><h4 className="ct">Form</h4><Explain of="form" /></div>}
          {only !== "fitness" && <Chart build={buildForm} height={only ? "fill" : 140} group="load" onPointer={setAt} label="Form לאורך התקופה" />}
        </div>
      )}
    </Card>
  );
}

// --- the period ------------------------------------------------------------------------

function Totals({ data, kind }: { data: Summary | null; kind: string }) {
  const count = useCountUp<HTMLDivElement>();
  const t = data?.totals;
  const prev = data?.previous;
  const rows: { icon: IconName; label: string; unit?: string; value?: string; delta?: Delta }[] = [
    { icon: "bars", label: "אימונים", value: t && fmt(t.workouts), delta: t && prev && change(t.workouts, prev.workouts, kind) },
    { icon: "route", label: "מרחק", unit: "ק״מ", value: t && fmt(t.distance_km, t.distance_km < 100 ? 1 : 0), delta: t && prev && change(t.distance_km, prev.distance_km, kind) },
    { icon: "clock", label: "זמן אימון", unit: "ש׳", value: t && fmt(t.hours, 1), delta: t && prev && change(t.hours, prev.hours, kind) },
    { icon: "mountain", label: "טיפוס", unit: "מ׳", value: t && fmt(t.elevation_m) },
  ];
  return (
    <Card title="סיכום התקופה" icon="calendarCheck" className="d6 period-totals">
      <div className="numbers" ref={count}>
        {rows.map((r) => (
          <div key={r.label} className="glass-tile">
            <div className="ct"><Icon name={r.icon} size={18} />{r.label}</div>
            {r.value === undefined ? <div className="skeleton" style={{ height: 34 }} /> : <div className="big"><span className="num">{r.value}</span>{r.unit && <> <small>{r.unit}</small></>}</div>}
            {r.delta && <div className="sub">{r.delta.text}</div>}
          </div>
        ))}
      </div>
    </Card>
  );
}

function SportBars({ hours }: { hours: HoursBucket[] | undefined }) {
  const [muscles, setMuscles] = useState(false);
  const rows = SPORTS
    .map((s) => ({ ...s, total: (hours ?? []).reduce((a, b) => a + (Number(b[s.key]) || 0), 0) }))
    .filter((s) => s.total > 0)
    .sort((a, b) => b.total - a.total);
  const most = Math.max(1, ...rows.map((r) => r.total));
  return (
    <Card title="שעות לפי ענף" icon="clock" className="d6" explain="sports">
      {!hours ? <ChartPlaceholder height={200} /> : !rows.length ? (
        <EmptyState icon="calendar" text="אין אימונים בתקופה הזו. החצים למעלה עוברים לתקופה קודמת." />
      ) : (
        <div className="hbars">
          {rows.map((r) => {
            const inside = (
              <>
                <Icon name={r.icon} size={22} />
                <span>{r.label}</span>
                <span className="v"><span className="num">{fmt(r.total, 1)}</span> ש׳{r.key === "strength" && <Icon name="chevronLeft" size={16} />}</span>
                <i><b style={{ "--w": `${(100 * r.total) / most}%`, "--c": r.color } as CSSProperties} /></i>
              </>
            );
            return r.key === "strength"
              ? <button key={r.key} type="button" className="row" onClick={() => setMuscles(true)}>{inside}</button>
              : <div key={r.key} className="row">{inside}</div>;
          })}
        </div>
      )}
      {muscles && <MonthMuscles onClose={() => setMuscles(false)} />}
    </Card>
  );
}

function HoursCard({ data, kind, fill }: { data: Summary | null; kind: string; fill?: boolean }) {
  const [hidden, toggle] = useHidden();
  const hours = data?.hours_by_sport;
  const build = useCallback((p: Palette) => hoursBySport(p, hours ?? [], kind, hidden), [hours, kind, hidden]);
  const shown = SPORTS.filter((s) => hours?.some((b) => Number(b[s.key]) > 0));
  if (hours && !shown.length) return null; // the bars above already say the period is empty
  return (
    <Card id="workouts-hours" title={data?.bucket === "week" ? "שעות בכל שבוע" : "שעות בכל יום"} icon="bars" explain="hours">
      {hours ? <Chart build={build} height={fill ? "fill" : 220} label="שעות אימון לפי ענף" /> : <ChartPlaceholder height={220} />}
      {shown.length > 1 && <Switches items={shown} hidden={hidden} onToggle={toggle} />}
    </Card>
  );
}

// --- the year ----------------------------------------------------------------------------

const DAY_NAMES = ["א׳", "ב׳", "ג׳", "ד׳", "ה׳", "ו׳", "ש׳"];
const isoOf = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;

const LoadScale = () => <div className="scale" dir="ltr"><span>יום קל</span><i /><span>יום עמוס</span></div>;

/** The last weeks, a row each, with the day's load written in its square. */
function HeatCard({ data, rows = 12 }: { data: Calendar | null; rows?: number }) {
  const loads = new Map(data?.days.map((d) => [d.date, d.load]));
  const today = new Date();
  today.setHours(0, 0, 0, 0);
  const weeks = Array.from({ length: rows }, (_, w) => Array.from({ length: 7 }, (_, i) => {
    const d = new Date(today);
    d.setDate(today.getDate() - today.getDay() - (rows - 1 - w) * 7 + i);
    return d;
  }));
  const most = Math.max(60, ...weeks.flat().map((d) => loads.get(isoOf(d)) ?? 0));
  return (
    <Card title="עומס לפי יום" icon="calendar" className="d6 m12" explain="daily" caption={`${rows} השבועות האחרונים`}>
      {!data ? <ChartPlaceholder height={320} /> : (
        <>
          <div className="heat" dir="ltr" role="table" aria-label={`עומס לפי יום, ${rows} שבועות`}>
            <div role="row"><span role="columnheader" />{DAY_NAMES.map((d) => <span key={d} role="columnheader">{d}</span>)}</div>
            {weeks.map((week) => (
              <div key={isoOf(week[0])} role="row">
                <span role="rowheader" className="num">{week[0].getDate()}.{week[0].getMonth() + 1}</span>
                {week.map((d) => {
                  const load = loads.get(isoOf(d)) ?? 0;
                  const t = load / most;
                  return (
                    <span
                      key={isoOf(d)} role="cell" className={`num${t > 0.62 ? " hot" : ""}${d > today ? " later" : ""}`}
                      style={{ "--t": `${load ? Math.round(14 + t * 86) : 0}%` } as CSSProperties}
                      title={`${d.getDate()}.${d.getMonth() + 1}: ${load ? `עומס ${Math.round(load)}` : "ללא אימון"}`}
                    >
                      {load ? Math.round(load) : ""}
                    </span>
                  );
                })}
              </div>
            ))}
          </div>
          <LoadScale />
        </>
      )}
    </Card>
  );
}

/** The year grid takes the card's width, and scrolls sideways where 53 columns don't fit. */
function YearCard({ data }: { data: Calendar | null }) {
  const ref = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  useEffect(() => {
    if (!ref.current) return;
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    observer.observe(ref.current);
    return () => observer.disconnect();
  }, []);
  const cell = Math.max(10, Math.floor((width - 24) / 54));
  const full = Math.max(width, cell * 54 + 24);
  const build = useCallback((p: Palette) => yearCalendar(p, data!.start, data!.end, data!.days, cell), [data, cell]);
  // Start at the newest weeks: the chart runs left to right inside a right-to-left page.
  useEffect(() => {
    if (ref.current && data) ref.current.scrollLeft = ref.current.scrollWidth;
  }, [data, full]);
  return (
    <Card title="השנה יום אחרי יום" icon="calendarCheck" explain="daily">
      <div ref={ref} className="year-scroll" dir="ltr" tabIndex={0} role="group" aria-label="לוח שנתי של עומס האימונים">
        {data && width > 0 ? <div style={{ width: full }}><Chart build={build} height={cell * 7 + 34} label="עומס האימונים בכל יום בשנה" /></div> : <ChartPlaceholder height={120} />}
      </div>
      <LoadScale />
    </Card>
  );
}

// --- the wide layout's one chart card ----------------------------------------------------------

const VIEWS = [
  { key: "fitness", label: "כושר ועייפות" },
  { key: "form", label: "Form" },
  { key: "hours", label: "שעות" },
  { key: "weeks", label: "עומס יומי" },
  { key: "year", label: "השנה" },
  { key: "last", label: "האימון האחרון" },
] as const;
type View = (typeof VIEWS)[number]["key"];

/** On a computer everything fits one screen, so the charts take turns in one large card. */
function Charts({ summary, load, calendar, kind, stale }: {
  summary: Summary | null; load: Load | null; calendar: Calendar | null; kind: string; stale: boolean;
}) {
  const [view, setView] = useState<View>("fitness");
  return (
    <section className={`card chart-views view-${view}`} id="workouts-form">
      <GlassSegmented<View> label="מה מוצג" options={VIEWS} value={view} onChange={setView} />
      {(view === "fitness" || view === "form") && <LoadCard key={view} days={load?.days} week={kind === "week"} stale={stale} only={view} />}
      {view === "hours" && <><SportBars hours={summary?.hours_by_sport} /><HoursCard data={summary} kind={kind} fill /></>}
      {view === "weeks" && <HeatCard data={calendar} rows={window.innerHeight < 820 ? 6 : 8} />}
      {view === "year" && <YearCard data={calendar} />}
      {view === "last" && <LastWorkout />}
    </section>
  );
}

// --- the screen ------------------------------------------------------------------------------

const FAILED = <EmptyState card icon="alert" title="חלק מהנתונים לא נטענו" text="בדרך כלל זה חולף תוך רגע." action={RETRY} />;

export function Workouts() {
  const wide = useWide();
  return (
    <>
      <PageHeader title="אימונים" subtitle="התוכנית, העומס וכל מה שכבר בוצע." />
      <HistoryBanner />
      {wide ? <Desk /> : <Phone />}
    </>
  );
}

function Desk() {
  const range = useRange();
  const board = useBoard("workouts");
  const query = `kind=${range.kind}&offset=${range.offset}`;
  const summary = useApi<Summary>(`/api/workouts?${query}`);
  const load = useApi<Load>(`/api/load?${query}`, true);
  const calendar = useApi<Calendar>("/api/calendar");
  return (
    <div className={`${board} onepage train`}>
      <ScheduleCard />
      <RangeSelector />
      <div className="train-main">
        {summary.error || load.error ? FAILED : (
          <>
            <Totals data={summary.data} kind={range.kind} />
            <Charts summary={summary.data} load={load.data} calendar={calendar.data} kind={range.kind} stale={load.stale} />
          </>
        )}
      </div>
      <ActivityList id="workouts-list" footer={<ManualEntry />} />
    </div>
  );
}

/** A phone gets the essentials only. The rest of the charts are on the website, on a computer. */
function Phone() {
  const range = useRange();
  const board = useBoard("workouts");
  const load = useApi<Load>(`/api/load?kind=${range.kind}&offset=${range.offset}`, true);
  const calendar = useApi<Calendar>("/api/calendar");
  return (
    <div className={board}>
      <WeekCard />
      <RangeSelector />
      {load.error ? FAILED : <LoadCard days={load.data?.days} week={range.kind === "week"} stale={load.stale} />}
      <ActivityList id="workouts-list" footer={<ManualEntry />} />
      {!calendar.error && <HeatCard data={calendar.data} />}
      {!calendar.error && <YearCard data={calendar.data} />}
    </div>
  );
}
