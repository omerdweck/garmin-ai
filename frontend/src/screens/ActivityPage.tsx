import { useCallback, useEffect, useMemo, useState } from "react";
import { apiGet, planner } from "../api";
import { Chart, type Palette } from "../charts/Chart";
import { CHART_GROUP, lengthsChart, metricChart, paceOf, sampleAt, STROKE_COLOR, STROKE_LABEL, swolfChart, xAxisOf, type Length, type Points, type Series } from "../charts/activityCharts";
import { GlassSegmented } from "../components/GlassSegmented";
import { Explain } from "../components/Explain";
import type { ExplainKey } from "../explanations";
import { RouteMap } from "../components/RouteMap";
import { Icon, type IconName } from "../components/icons";
import { Sheet } from "../components/Sheet";
import { MuscleMap, type MuscleSummary } from "../components/MuscleMap";
import { EmptyState } from "../components/ui";
import { duration, fmt, pace, plain, watchTime, when } from "../format";
import { refreshAll } from "../hooks/useApi";
import { useWide } from "../hooks/useWide";
import { useNav } from "../nav";
import { sportOf } from "../sports";
import "./activity.css";

type Split = { index: number; meters: number; seconds: number; pace: number; avg_hr: number | null; gain: number };
type Detail = {
  points: Points; track: [number, number][]; splits: Split[]; split_meters: number;
  laps: unknown[]; lengths: Length[]; zones: { zone: number; seconds: number; low: number | null }[]; drift: number | null;
  /** 2+: foot cadence is steps a minute. Before that it was one foot (half). */
  version?: number;
};
type Activity = {
  id: number; name: string; sport: string; type: string; start: string; seconds: number; meters: number;
  avg_hr: number | null; max_hr: number | null; calories: number | null; manual: boolean;
  extra: Record<string, number | string>;
  sets: { exercise: string | null; muscle: string | null; reps: number | null; kg: number | null; seconds: number }[];
  muscles?: MuscleSummary | null;
  detail: Detail | null;
  status: "ready" | "pending" | "busy" | "manual";
};

type Tab = "metrics" | "splits" | "charts" | "zones";

const FOOT_SPORTS = new Set(["running", "walking", "hiking"]);

const POLL_MS = 4000;
const POLL_LIMIT = 30; // two minutes
const ACCENT = "#f07b3f"; // a plain value: Leaflet draws the route on its own

function useActivity(id: number) {
  const [data, setData] = useState<Activity | null>(null);
  const [error, setError] = useState(false);
  useEffect(() => {
    let alive = true;
    let tries = 0;
    let timer: number | undefined;
    const load = async () => {
      try {
        const body = await apiGet<Activity>(`/api/activities/${id}`);
        if (!alive) return;
        setData(body);
        // The detail is being fetched from Garmin by the worker: ask again shortly.
        if (body.status === "pending" && ++tries < POLL_LIMIT) timer = window.setTimeout(load, POLL_MS);
      } catch {
        if (alive) setError(true);
      }
    };
    load();
    return () => {
      alive = false;
      window.clearTimeout(timer);
    };
  }, [id]);
  return { data, error };
}

function Stat({ value, unit, label }: { value: string; unit?: string; label: string }) {
  return (
    <div className="hero-stat">
      <div className="hero-value"><span className="num">{value}</span>{unit && <small>{unit}</small>}</div>
      <div className="hero-label">{label}</div>
    </div>
  );
}

/** Garmin's average speed; time / distance only for a manual entry. */
function avgSpeed(a: Activity): number | null {
  const garmin = Number(a.extra.avg_speed);
  if (garmin > 0) return garmin;
  return a.meters && a.seconds ? a.meters / a.seconds : null;
}

/** The four numbers in the dark card: what matters most for this kind of workout. */
function heroStats(a: Activity): { value: string; unit?: string; label: string }[] {
  // Garmin's own numbers, exactly as the watch shows them: the timer time
  // (not moving time, which also drops the moments you stood still with the
  // timer running) and the average speed the watch computed.
  const speed = avgSpeed(a);
  const time = { value: watchTime(a.seconds), label: "משך זמן" };
  const kcal = { value: a.calories ? fmt(a.calories) : "—", unit: "kcal", label: "קלוריות" };
  if (a.sport === "swimming") {
    return [
      { value: fmt(a.meters), unit: "m", label: "מרחק" }, time,
      { value: pace(speed, 100), unit: "/100m", label: "קצב ממוצע" }, kcal,
    ];
  }
  if (a.sport === "cycling") {
    return [
      { value: fmt(a.meters / 1000, 1), unit: "km", label: "מרחק" }, time,
      { value: speed ? fmt(speed * 3.6, 1) : "—", unit: "km/h", label: "מהירות ממוצעת" }, kcal,
    ];
  }
  if (a.meters > 0) {
    return [
      { value: fmt(a.meters / 1000, 2), unit: "km", label: "מרחק" }, time,
      { value: pace(speed), unit: "/km", label: "קצב ממוצע" }, kcal,
    ];
  }
  return [
    time, kcal,
    { value: a.avg_hr ? String(a.avg_hr) : "—", unit: "bpm", label: "דופק ממוצע" },
    { value: a.extra.sets ? String(a.extra.sets) : a.max_hr ? String(a.max_hr) : "—", label: a.extra.sets ? "סטים" : "דופק מקסימלי" },
  ];
}

/** One reading through the workout: its two numbers on the title's line, and the chart. */
function MetricCard({ icon, title, explain, left, right, points, series, onPointer, fill }: {
  icon: IconName; title: string; explain: ExplainKey;
  left: [string, string | null]; right: [string, string | null];
  points: Points; series: Series; onPointer: (i: number | null, along: number | null) => void; fill?: boolean;
}) {
  const build = useCallback((p: Palette) => metricChart(p, points, series), [points, series]);
  return (
    <section className="act-card act-metric">
      <div className="act-metric-head has-explain">
        <h3 className="ct"><Icon name={icon} size={19} />{title}</h3>
        <div className="act-nums">{[left, right].map(([label, value]) => value && <span key={label}><small>{label}</small><b className="act-value">{value}</b></span>)}</div>
        <Explain of={explain} />
      </div>
      <Chart build={build} height={fill ? "fill" : 120} label={title} group={CHART_GROUP} onPointer={onPointer} />
    </section>
  );
}

/** One chart in the "all together" tab; memoized so moving the cursor doesn't redraw it. */
function ChartRow({ label, points, series, height, onPointer }: {
  label: string; points: Points; series: Series; height: number; onPointer: (i: number | null, along: number | null) => void;
}) {
  const build = useCallback((p: Palette) => metricChart(p, points, series), [points, series]);
  return (
    <>
      <div className="act-small">{label}</div>
      <Chart build={build} height={height} group={CHART_GROUP} onPointer={onPointer} />
    </>
  );
}

function SplitsTable({ splits, unit, sport }: { splits: Split[]; unit: number; sport: string }) {
  if (!splits.length) return <p className="act-empty">אין splits לאימון הזה.</p>;
  const paces = splits.map((s) => s.pace);
  const fastest = Math.min(...paces);
  const slowest = Math.max(...paces);
  const avg = paces.reduce((a, b) => a + b, 0) / paces.length;
  const label = sport === "cycling" ? "קמ״ש" : "קצב";
  return (
    <section className="act-card">
      <div className="act-card-head has-explain"><Explain of="splits" /><h3 className="ct"><Icon name="clock" size={20} />{unit === 1000 ? "לכל ק״מ" : `לכל ${unit / 1000} ק״מ`}</h3></div>
      <div className="splits">
        <div className="split-row split-head"><span>{unit === 1000 ? "ק״מ" : "קטע"}</span><span>{label}</span><span /><span>דופק</span></div>
        {splits.map((s) => {
          const width = 30 + 70 * (slowest === fastest ? 1 : (slowest - s.pace) / (slowest - fastest));
          const value = sport === "cycling" ? fmt((unit / s.pace) * 3.6, 1) : duration(s.pace);
          return (
            <div key={s.index} className="split-row">
              <span className="num">{s.meters < unit ? fmt(s.meters / 1000, 2) : s.index}</span>
              <span className="num">{value}</span>
              <span className="split-bar"><i style={{ width: `${width}%`, background: s.pace <= avg ? "var(--orange)" : "color-mix(in srgb, var(--orange) 38%, transparent)" }} /></span>
              <span className="num act-muted">{s.avg_hr ?? "—"}</span>
            </div>
          );
        })}
      </div>
    </section>
  );
}

function Zones({ zones, drift }: { zones: Detail["zones"]; drift: number | null }) {
  const [why, setWhy] = useState(false);
  const total = zones.reduce((a, z) => a + z.seconds, 0);
  return (
    <>
      <section className="act-card">
        <div className="act-card-head has-explain"><Explain of="zones" /><h3 className="ct"><Icon name="heart" size={20} />זמן באזורי דופק</h3></div>
        {total === 0 ? <p className="act-empty">אין נתוני דופק לאימון הזה.</p> : zones.map((z) => (
          <div key={z.zone} className="zone-row">
            <span className="zone-name">אזור {z.zone}{z.low ? <small className="num"> {z.low}+</small> : null}</span>
            <span className="zone-bar"><i style={{ width: `${(100 * z.seconds) / total}%`, background: `var(--zone-${z.zone})` }} /></span>
            <span className="num zone-time">{duration(z.seconds)}</span>
          </div>
        ))}
        {drift !== null && (
          <button type="button" className="drift" onClick={() => setWhy(true)}>
            <Icon name="pulse" size={18} />עליית דופק <b><bdi dir="ltr">{drift > 0 ? "+" : ""}{drift}%</bdi></b><span>מה זה?</span>
          </button>
        )}
      </section>
      {why && drift !== null && (
        <Sheet title="עליית דופק (Cardiac drift)" narrow onClose={() => setWhy(false)}>
          <div className="act-big"><bdi dir="ltr">{drift > 0 ? "+" : ""}{drift}%</bdi></div>
          <p className="act-caption">
            כשהגוף מתעייף או מתחמם, הלב פועם מהר יותר כדי לשמור על אותו קצב.
            בכל חצי של האימון מחלקים את הדופק הממוצע במהירות הממוצעת, ומשווים את החצי השני לראשון.
          </p>
          <p className="act-caption">
            {drift > 0
              ? <>באימון הזה: ביחס למהירות, הדופק בחצי השני היה גבוה ב־{drift}% מאשר בחצי הראשון.</>
              : <>באימון הזה: ביחס למהירות, הדופק בחצי השני לא היה גבוה יותר מאשר בחצי הראשון.</>}
          </p>
          <p className="act-caption">
            כלל אצבע: עד 5% הגוף החזיק יציב. מעל 5% יכול להעיד על עייפות, חום או חוסר נוזלים. באימון עם עליות או קטעים מהירים המספר פחות אמין, כי גם המהירות משתנה.
          </p>
        </Sheet>
      )}
    </>
  );
}

function Lengths({ lengths, fill }: { lengths: Length[]; fill?: boolean }) {
  const build = useCallback((p: Palette) => lengthsChart(p, lengths), [lengths]);
  const buildSwolf = useCallback((p: Palette) => swolfChart(p, lengths), [lengths]);
  const strokes = [...new Set(lengths.map((l) => l.stroke).filter(Boolean))] as string[];
  const swolf = lengths.map((l) => l.swolf).filter((v): v is number => v != null);
  return (
    <section className="act-card act-lengths">
      <div className="act-card-head has-explain"><Explain of="lengths" /><h3 className="ct"><Icon name="swim" size={20} />בריכות</h3></div>
      <div className="act-pair">
        <div><div className="act-small">בריכות</div><div className="act-big">{lengths.length}</div></div>
        <div><div className="act-small">SWOLF ממוצע</div><div className="act-big">{swolf.length ? Math.round(swolf.reduce((a, b) => a + b, 0) / swolf.length) : "—"}</div></div>
      </div>
      <Chart build={build} height={fill ? "fill" : 140} label="זמן לכל בריכה" />
      <div className="chart-notes">
        {strokes.map((s) => <span key={s}><i className="swatch" style={{ background: STROKE_COLOR[s] ?? "var(--orange)" }} />{STROKE_LABEL[s] ?? s}</span>)}
      </div>
      {swolf.length > 0 && <><div className="act-small" style={{ marginTop: 10 }}>SWOLF לכל בריכה</div><Chart build={buildSwolf} height={fill ? "fill" : 110} label="SWOLF לכל בריכה" /></>}
    </section>
  );
}

function Sets({ sets }: { sets: Activity["sets"] }) {
  if (!sets.length) return <p className="act-empty">Garmin לא זיהתה סטים באימון הזה.</p>;
  return (
    <section className="act-card">
      <div className="act-card-head"><h3 className="ct"><Icon name="weight" size={20} />סטים</h3></div>
      <ul className="sets">
        {sets.map((s, i) => (
          <li key={i}>
            <span className="set-n num">{i + 1}</span>
            <span className="set-name">{s.exercise ?? "תרגיל לא מזוהה"}{s.muscle && <small> · {s.muscle}</small>}</span>
            <span className="num">{s.reps ? `${s.reps}×` : duration(s.seconds)}{s.kg ? ` ${s.kg} ק״ג` : ""}</span>
          </li>
        ))}
      </ul>
    </section>
  );
}

function Summary({ a }: { a: Activity }) {
  const rows: [string, string][] = [];
  const e = a.extra;
  if (Number(e.elevation_gain) > 0) rows.push(["טיפוס", `${fmt(Number(e.elevation_gain))} מ׳`]);
  if (e.cadence) rows.push(["Cadence ממוצע", `${fmt(Number(e.cadence))} צעדים/דק׳`]);
  if (e.bike_cadence) rows.push(["Cadence ממוצע", `${fmt(Number(e.bike_cadence))} סיבובים/דק׳`]);
  if (e.avg_power) rows.push(["הספק ממוצע", `${fmt(Number(e.avg_power))} W`]);
  if (e.aerobic_te != null) rows.push(["Training Effect", `${Number(e.aerobic_te).toFixed(1)} אירובי · ${Number(e.anaerobic_te ?? 0).toFixed(1)} אנאירובי`]);
  if (e.load != null) rows.push(["עומס האימון", fmt(Number(e.load))]);
  if (!rows.length) return null;
  return (
    <section className="act-card">
      <ul className="act-list">{rows.map(([k, v]) => <li key={k}><span>{k}</span><span className="act-value">{v}</span></li>)}</ul>
    </section>
  );
}

export function ActivityPage({ id }: { id: number }) {
  const { data: a, error } = useActivity(id);
  const nav = useNav();
  const [tab, setTab] = useState<Tab>("metrics");
  const [cursor, setCursor] = useState<[number, number] | null>(null);
  const [bigMap, setBigMap] = useState(false);
  const roomy = useWide();

  const d = a?.detail ?? null;
  const points = d?.points;
  const sport = a ? sportOf(a.sport) : null;

  const onPointer = useCallback((_: number | null, along: number | null) => {
    if (along === null || !points) return setCursor(null);
    const index = sampleAt(xAxisOf(points).values, along);
    const lat = points.lat[index];
    const lon = points.lon[index];
    setCursor(lat != null && lon != null ? [lat, lon] : null);
  }, [points]);

  const series = useMemo(() => {
    if (!points) return null;
    const paces = points.speed.map(paceOf);
    // Standing still is a gap, not a drop to 0. Workouts saved before version 2
    // hold one foot's count on foot sports, so it is doubled to steps a minute.
    const doubled = (d?.version ?? 1) < 2 && FOOT_SPORTS.has(a?.sport ?? "");
    const cadence = points.cad.map((c) => (c && c > 0 ? (doubled ? c * 2 : c) : null));
    return {
      hr: { scale: "heart", values: points.hr, format: (v: number) => `${Math.round(v)}` } as Series,
      // Fast is up: fewer seconds per km are drawn higher.
      pace: { scale: "pace", inverse: true, values: paces, format: (v: number) => duration(v) } as Series,
      speed: { scale: "speed", values: points.speed.map((s) => (s != null ? +(s * 3.6).toFixed(1) : null)), format: (v: number) => `${v}` } as Series,
      elev: { scale: "elevation", values: points.elev, format: (v: number) => `${Math.round(v)}` } as Series,
      cad: { scale: "cadence", values: cadence, format: (v: number) => `${Math.round(v)}`, area: false } as Series,
      power: { scale: "power", values: points.power, format: (v: number) => `${Math.round(v)}` } as Series,
    };
  }, [points, d?.version, a?.sport]);

  if (error) {
    return (
      <div className="act-page">
        <EmptyState
          card icon="watch" title="האימון לא נטען"
          text="ייתכן שהוא נמחק ב-Garmin, או שהחיבור נקטע לרגע."
          action={{ label: "לרשימת האימונים", run: () => nav.openTab("workouts", "workouts-list") }}
        />
      </div>
    );
  }
  if (!a || !sport) return <div className="act-page"><div className="skeleton" style={{ height: 420, borderRadius: 24 }} /></div>;

  const isSwim = a.sport === "swimming";
  const isStrength = a.type === "strength_training";
  const tabs: [Tab, string][] = isStrength
    ? [["metrics", "מדדים"], ["zones", "אזורי דופק"]]
    : [["metrics", "מדדים"], ["splits", isSwim ? "בריכות" : a.sport === "cycling" ? "מהירות" : "קצב"], ["charts", "גרפים"], ["zones", "אזורי דופק"]];
  const hrValues = points?.hr.filter((v): v is number => v != null) ?? [];
  const paceValues = series?.pace.values.filter((v): v is number => v != null) ?? [];
  const elevGain = Number(a.extra.elevation_gain ?? 0);
  const x = points ? xAxisOf(points) : null;

  // With no detail (entered by hand, still loading) there is nothing to lay out in columns.
  const wide = roomy && (d !== null || isStrength);

  const charts = points && series ? [
    hrValues.length > 0 && (
      <MetricCard key="hr" icon="heart" title="דופק" explain="heart" points={points} series={series.hr} onPointer={onPointer} fill={wide}
        left={["ממוצע", `${a.avg_hr ?? Math.round(hrValues.reduce((s, v) => s + v, 0) / hrValues.length)} bpm`]}
        right={["מקסימום", `${a.max_hr ?? Math.max(...hrValues)} bpm`]} />
    ),
    !isSwim && !isStrength && paceValues.length > 0 && (a.sport === "cycling" ? (
      <MetricCard key="speed" icon="bike" title="מהירות" explain="speed" points={points} series={series.speed} onPointer={onPointer} fill={wide}
        left={["ממוצעת", `${fmt((avgSpeed(a) ?? 0) * 3.6, 1)} קמ״ש`]}
        right={["מקסימלית", `${fmt(Number(a.extra.max_speed ?? 0) * 3.6, 1)} קמ״ש`]} />
    ) : (
      <MetricCard key="pace" icon="clock" title="קצב" explain="pace" points={points} series={series.pace} onPointer={onPointer} fill={wide}
        left={["ממוצע", `${pace(avgSpeed(a))} /km`]}
        right={["הכי מהיר", `${duration(Math.min(...paceValues))} /km`]} />
    )),
    points.elev.some((v) => v != null) && x?.byDistance && (
      <MetricCard key="elev" icon="mountain" title="גובה" explain="elevation" points={points} series={series.elev} onPointer={onPointer} fill={wide}
        left={["טיפוס", `${fmt(elevGain)} מ׳`]} right={["ירידה", `${fmt(Number(a.extra.elevation_loss ?? 0))} מ׳`]} />
    ),
    points.power.some((v) => v != null) && (
      <MetricCard key="power" icon="zap" title="הספק" explain="power" points={points} series={series.power} onPointer={onPointer} fill={wide}
        left={["ממוצע", a.extra.avg_power ? `${fmt(Number(a.extra.avg_power))} W` : null]} right={["מנורמל", a.extra.norm_power ? `${fmt(Number(a.extra.norm_power))} W` : null]} />
    ),
  ].filter(Boolean) : [];

  const map = d && d.track.length > 1 ? (
    <div className="hero-map">
      <RouteMap track={d.track} color={ACCENT} cursor={cursor} height={wide ? "100%" : bigMap ? 380 : 190} />
      {!wide && (
        <button className="map-expand" onClick={() => setBigMap((b) => !b)} aria-label={bigMap ? "הקטנת המפה" : "הגדלת המפה"}>
          <Icon name={bigMap ? "shrink" : "expand"} size={18} />
        </button>
      )}
    </div>
  ) : null;

  const hero = (
    <section className="hero">
      <div className="hero-head">
        <span className="hero-icon" ><Icon name={sport.icon} size={24} /></span>
        <div>
          <div className="hero-title">{a.name || sport.label}{a.manual ? " (ידני)" : ""}</div>
          <div className="hero-sub">{wide ? when(a.start) : String(a.extra.te_label ?? "").replace(/_/g, " ").toLowerCase() || sport.label}</div>
        </div>
      </div>
      <div className="hero-grid">{heroStats(a).map((s) => <Stat key={s.label} {...s} />)}</div>
      {map}
    </section>
  );

  const muscles = isStrength && a.muscles && a.muscles.muscles.length > 0 ? (
    <section className="act-card act-muscles">
      <div className="act-card-head"><h3 className="ct"><Icon name="weight" size={20} />השרירים שעבדו</h3></div>
      <MuscleMap data={a.muscles} />
    </section>
  ) : null;

  // A computer: the whole workout on one screen. What it was and where on
  // one side, how it went on the other; a long list scrolls inside its card.
  if (wide) {
    // Without a map or a muscle map the side has room, and the charts need it.
    const zones = <Zones zones={d?.zones ?? []} drift={d?.drift ?? null} />;
    const splits = !isSwim && !isStrength && d && d.splits.length > 0 && <SplitsTable splits={d.splits} unit={d.split_meters} sport={a.sport} />;
    return (
      <div className="act-page act-board">
        <div className="act-side">{hero}{isStrength && muscles && <Sets sets={a.sets} />}{!map && !muscles && <><Summary a={a} />{zones}</>}</div>
        <div className="act-main">
          {muscles}
          {isStrength && !muscles && <Sets sets={a.sets} />}
          {isSwim && d && <Lengths lengths={d.lengths} fill />}
          {charts.length > 0 && <div className={`act-charts n${charts.length}`}>{charts}</div>}
          {(map || muscles || splits) && (
            <div className="act-foot">
              {(map || muscles) && zones}
              {splits}
              {(map || muscles) && <Summary a={a} />}
            </div>
          )}
        </div>
      </div>
    );
  }

  return (
    <div className="act-page">
      <header className="act-top">
        <h1>פרטי אימון</h1>
        <div className="act-date">{when(a.start)}</div>
      </header>
      {hero}

      {a.status === "manual" && <p className="act-empty">אימון שהוזן ידנית: אין לו מפה וגרפים, רק את מה שהוזן.</p>}
      {a.status === "pending" && (
        <div className="act-loading"><div className="skeleton" style={{ height: 150, borderRadius: 20 }} /><p>טוען את פרטי האימון מ-Garmin…</p></div>
      )}
      {a.status === "busy" && <p className="act-empty">Garmin עמוסה כרגע. אפשר לפתוח שוב בעוד כמה דקות.</p>}

      {(d || isStrength) && (
        <>
          <GlassSegmented<Tab>
            className="act-tabs"
            role="tablist"
            label="תצוגת האימון"
            options={tabs.map(([key, label]) => ({ key, label }))}
            value={tab}
            onChange={setTab}
          />

          {tab === "metrics" && <>{muscles}{isStrength && <Sets sets={a.sets} />}{charts}<Summary a={a} /></>}

          {tab === "splits" && d && (isSwim ? <Lengths lengths={d.lengths} /> : <SplitsTable splits={d.splits} unit={d.split_meters} sport={a.sport} />)}

          {tab === "charts" && points && series && (
            <section className="act-card">
              <div className="act-card-head has-explain"><Explain of="together" /><h3 className="ct"><Icon name="bars" size={20} />הכול ביחד</h3></div>
              {hrValues.length > 0 && <ChartRow label="דופק" points={points} series={series.hr} height={100} onPointer={onPointer} />}
              {paceValues.length > 0 && !isSwim && (
                <ChartRow label={a.sport === "cycling" ? "מהירות" : "קצב"} points={points}
                  series={a.sport === "cycling" ? series.speed : series.pace} height={100} onPointer={onPointer} />
              )}
              {points.elev.some((v) => v != null) && <ChartRow label="גובה" points={points} series={series.elev} height={100} onPointer={onPointer} />}
              {series.cad.values.some((v) => v != null) && (
                <ChartRow label={a.sport === "cycling" ? "Cadence · סיבובי פדלים לדקה" : "Cadence · צעדים לדקה"}
                  points={points} series={series.cad} height={90} onPointer={onPointer} />
              )}
            </section>
          )}

          {tab === "zones" && <Zones zones={d?.zones ?? []} drift={d?.drift ?? null} />}
        </>
      )}

      {a.manual && <DeleteManual id={a.id} />}
    </div>
  );
}

/** Only a workout entered by hand can be deleted here; the rest belong to Garmin. */
function DeleteManual({ id }: { id: number }) {
  const nav = useNav();
  const [asking, setAsking] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const remove = async () => {
    setBusy(true);
    const result = await planner("manual_delete", { activity_id: id });
    setBusy(false);
    if (!result.ok) return setError(plain(result.message ?? "לא הצלחתי למחוק. אפשר לנסות שוב."));
    void refreshAll();
    nav.openTab("workouts", "workouts-list");
  };
  return (
    <div className="act-delete">
      {asking ? (
        <>
          <p className="sub">למחוק את האימון? אי אפשר לשחזר אותו.</p>
          <button type="button" className="pl-btn danger" disabled={busy} onClick={remove}>{busy ? "המחיקה מתבצעת…" : "מחיקה"}</button>
          <button type="button" className="pl-btn" disabled={busy} onClick={() => setAsking(false)}>ביטול</button>
        </>
      ) : (
        <button type="button" className="pl-btn" onClick={() => setAsking(true)}><Icon name="trash" size={18} />מחיקת האימון</button>
      )}
      {error && <p className="pl-notice bad" role="alert">{error}</p>}
    </div>
  );
}
