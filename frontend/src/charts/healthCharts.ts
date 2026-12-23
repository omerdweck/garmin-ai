/**
 * Charts for the health and goals tabs. Like workoutCharts.ts: data and
 * palette in, ECharts option out.
 */

import { alpha, bounds, barFill, base, glowLine, type Palette } from "./Chart";
import type { ChartOption } from "./echarts";

export type Point = [string, number];
export type Band = { mean: number; low: number; high: number } | null;
export type Span = { start: string; end: string };
export type SleepNight = {
  date: string; deep: number; light: number; rem: number; awake: number;
  score: number | null; bed: string | null; wake: string | null;
};

const parse = (iso: string) => new Date(`${iso}T00:00:00`);
const dayMonth = (iso: string) => {
  const d = parse(iso);
  return `${d.getDate()}.${d.getMonth() + 1}`;
};

const axisX = (p: Palette, dates: string[]) => ({
  type: "category" as const,
  data: dates,
  boundaryGap: false,
  axisLine: { show: false },
  axisTick: { show: false },
  axisLabel: { color: p.muted, fontSize: 11, formatter: dayMonth, hideOverlap: true },
});

const axisY = (p: Palette, extra: object = {}) => ({
  type: "value" as const,
  scale: true,
  axisLabel: { color: p.muted, fontSize: 11 },
  splitNumber: 4,
  splitLine: { lineStyle: { color: "rgba(255,244,230,0.07)" } },
  ...extra,
});

/** Every calendar day in [start, end], so gaps show as gaps rather than being squeezed out. */
function allDays(start: string, end: string): string[] {
  const out: string[] = [];
  for (let d = parse(start); d <= parse(end); d.setDate(d.getDate() + 1)) {
    out.push(`${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`);
  }
  return out;
}

export const NOT_MEASURED = "לא נמדד";

/**
 * A thin dashed line over the days without a reading, from the last measured
 * day to the next. It shows the line goes on, not what the value was.
 */
function bridges(xs: string[], values: (number | null)[], color: string): object {
  const data: (number | null)[] = values.map((v, i) => (v !== null && (values[i - 1] === null || values[i + 1] === null) ? v : null));
  const segments: object[] = [];
  let from = -1;
  values.forEach((v, i) => {
    if (v === null) return;
    if (from >= 0 && i - from > 1) segments.push([{ coord: [xs[from], values[from]] }, { coord: [xs[i], v] }]);
    from = i;
  });
  return {
    id: "gaps", type: "line", data, silent: true, symbol: "none", lineStyle: { opacity: 0 }, tooltip: { show: false }, z: 1,
    markLine: { silent: true, symbol: "none", label: { show: false }, animation: false, lineStyle: { color: alpha(color, 0.5), width: 1.5, type: [3, 5] }, data: segments },
  };
}

function movingAverage(values: (number | null)[], window: number): (number | null)[] {
  return values.map((_, i) => {
    const slice = values.slice(Math.max(0, i - window + 1), i + 1).filter((v): v is number => v !== null);
    return slice.length >= Math.ceil(window / 2) ? +(slice.reduce((a, b) => a + b, 0) / slice.length).toFixed(1) : null;
  });
}

/**
 * One health metric over the period: the daily line, the personal normal as
 * a shaded band, and the days the coach raised an alert about it.
 * Over a year the daily values become faint dots under a 7-day average.
 */
export function metricLine(
  p: Palette,
  opts: { start: string; end: string; days: Point[]; band: Band; alerts: Span[]; color: string; year: boolean; unit: string },
): ChartOption {
  const dates = allDays(opts.start, opts.end);
  const byDate = new Map(opts.days);
  const values = dates.map((d) => byDate.get(d) ?? null);

  const markArea = {
    silent: true,
    data: [
      ...(opts.band
        ? [[{ yAxis: opts.band.low, itemStyle: { color: p.cream, opacity: 0.08 } }, { yAxis: opts.band.high }]]
        : []),
      ...opts.alerts.map((a) => [
        { xAxis: a.start, itemStyle: { color: p.bad, opacity: 0.2 } },
        { xAxis: a.end },
      ]),
    ],
  };

  const range = bounds([...values, opts.band?.low, opts.band?.high]);
  const shown = opts.year ? movingAverage(values, 7) : values;
  const series: object[] = [
    ...(opts.year ? [{ id: "days", type: "scatter", symbolSize: 3, itemStyle: { color: opts.color, opacity: 0.3 }, data: values, silent: true, tooltip: { show: false } }] : []),
    { ...glowLine({ id: "main", name: opts.year ? "ממוצע 7 ימים" : undefined, xs: dates, values: shown, color: opts.color, floor: range.min }), connectNulls: opts.year, markArea },
    ...(opts.year ? [] : [bridges(dates, values, opts.color)]),
  ];

  return {
    ...base(p),
    grid: { left: 34, right: 8, top: 10, bottom: 22 },
    xAxis: axisX(p, dates),
    yAxis: axisY(p, range),
    tooltip: {
      ...(base(p).tooltip as object),
      valueFormatter: (v: unknown) => (v === null || v === undefined || v === "-" ? NOT_MEASURED : `${v} ${opts.unit}`),
    },
    series,
  };
}

const STAGES = [
  { key: "deep", label: "עמוקה", color: "#8f4218" },
  { key: "light", label: "קלה", color: "#c4551a" },
  { key: "rem", label: "REM", color: "#ff7a2a" },
  { key: "awake", label: "ערות", color: "#ffd2b0" },
] as const;

export const SLEEP_STAGES = STAGES;

/**
 * Hours by stage per night (per week, averaged, over a year), and the nights
 * the coach raised an alert about. The score has a chart of its own: two
 * scales in one chart are read wrong.
 */
export function sleepStages(p: Palette, nights: SleepNight[], year: boolean, alerts: Span[] = [], hidden: string[] = []): ChartOption {
  let rows: (SleepNight | { date: string; missing: true })[] = nights;
  if (!year && nights.length) {
    // Every calendar night has its place, so one that wasn't measured shows.
    const byDate = new Map(nights.map((n) => [n.date, n]));
    rows = allDays(nights[0].date, nights[nights.length - 1].date).map((date) => byDate.get(date) ?? { date, missing: true });
  }
  if (year) {
    const weeks = new Map<string, SleepNight[]>();
    for (const n of nights) {
      const d = parse(n.date);
      d.setDate(d.getDate() - d.getDay());
      const key = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
      weeks.set(key, [...(weeks.get(key) ?? []), n]);
    }
    const avg = (list: SleepNight[], k: "deep" | "light" | "rem" | "awake") => list.reduce((a, n) => a + n[k], 0) / list.length;
    rows = [...weeks.entries()].map(([date, list]) => {
      const scores = list.map((n) => n.score).filter((s): s is number => s !== null);
      return {
        date, deep: avg(list, "deep"), light: avg(list, "light"), rem: avg(list, "rem"), awake: avg(list, "awake"),
        score: scores.length ? Math.round(scores.reduce((a, b) => a + b, 0) / scores.length) : null, bed: null, wake: null,
      };
    });
  }
  const dates = rows.map((r) => r.date);
  // A row covers one night, or in the year view the week that starts on it.
  const lastDayOf = (iso: string) => {
    if (!year) return iso;
    const d = parse(iso);
    d.setDate(d.getDate() + 6);
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  };
  const alerted = dates.map((d) => alerts.some((a) => a.start <= lastDayOf(d) && a.end >= d));
  return {
    ...base(p),
    grid: { left: 34, right: 8, top: 10, bottom: 22 },
    // The second axis is hidden and carries only the alert shading: bars on
    // an axis of their own can fill the whole night without pushing the
    // stage bars aside, and a single night is still visible.
    xAxis: [
      { ...axisX(p, dates), boundaryGap: true },
      { type: "category", data: dates, show: false, axisPointer: { show: false } },
    ],
    yAxis: [
      axisY(p, { scale: false, axisLabel: { color: p.muted, fontSize: 11, formatter: "{value}" } }),
      { type: "value", min: 0, max: 100, show: false },
    ],
    tooltip: { ...(base(p).tooltip as object), axisPointer: { type: "shadow" } },
    series: [
      {
        id: "alert", name: "התראה", type: "bar", xAxisIndex: 1, yAxisIndex: 1, barWidth: "100%", silent: true, z: 0,
        itemStyle: { color: p.bad, opacity: 0.25 }, tooltip: { show: false },
        data: alerted.map((on) => (on ? 100 : null)),
      },
      ...STAGES.filter((s) => !hidden.includes(s.key)).map((s) => ({
        id: s.key, name: s.label, type: "bar", stack: "sleep", barMaxWidth: 16, itemStyle: { color: s.color, borderColor: p.card, borderWidth: 1, borderRadius: 3 },
        tooltip: { valueFormatter: (v: unknown) => (typeof v === "number" ? `${v.toFixed(1)} ש׳` : NOT_MEASURED) },
        data: rows.map((r) => ("missing" in r ? null : +(r[s.key] / 60).toFixed(2))),
      })),
    ],
  };
}

export const clock = (seconds: number) => {
  const s = Math.round(seconds);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = s % 60;
  return h ? `${h}:${String(m).padStart(2, "0")}:${String(sec).padStart(2, "0")}` : `${m}:${String(sec).padStart(2, "0")}`;
};

/** A predicted finish time over the year. Faster is lower, so the axis is flipped: up means better. */
export function raceTrend(p: Palette, days: Point[], color: string): ChartOption {
  const range = bounds(days.map((d) => d[1]));
  return {
    ...base(p),
    grid: { left: 46, right: 8, top: 8, bottom: 22 },
    xAxis: axisX(p, days.map((d) => d[0])),
    yAxis: axisY(p, { ...range, inverse: true, axisLabel: { color: p.muted, fontSize: 11, formatter: (v: number) => clock(v) } }),
    tooltip: { ...(base(p).tooltip as object), valueFormatter: (v: unknown) => clock(Number(v)) },
    series: [{
      ...glowLine({ id: "main", xs: days.map((d) => d[0]), values: days.map((d) => d[1]), color, floor: range.max }),
      areaStyle: { color: { type: "linear", x: 0, y: 0, x2: 0, y2: 1, colorStops: [{ offset: 0, color: alpha(color, 0.4) }, { offset: 1, color: alpha(color, 0) }] }, origin: "end" },
    }],
  };
}

export function simpleTrend(p: Palette, days: Point[], color: string): ChartOption {
  const range = bounds(days.map((d) => d[1]));
  return {
    ...base(p),
    grid: { left: 34, right: 8, top: 8, bottom: 22 },
    xAxis: axisX(p, days.map((d) => d[0])),
    yAxis: axisY(p, range),
    series: [glowLine({ id: "main", xs: days.map((d) => d[0]), values: days.map((d) => d[1]), color, floor: range.min })],
  };
}

// --- one day, hour by hour (the health tab's "day" view) ------------------------

type TimePoint = [number, number]; // epoch ms, value

const hhmm = (ms: number) => {
  const d = new Date(ms);
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
};

/**
 * One metric through a day on a real time axis: a line (heart rate,
 * stress, Body Battery) or bars (steps per 15 minutes). Gaps longer than
 * 20 minutes stay gaps - the watch was off the wrist - rather than being
 * drawn as a straight line across them.
 */
export function dayLine(
  p: Palette,
  opts: { points: TimePoint[]; start: number; end: number; color: string; unit: string; bars?: boolean; max?: number; restLine?: number | null },
): ChartOption {
  const data: (TimePoint | [number, null])[] = [];
  opts.points.forEach((pt, i) => {
    const prev = opts.points[i - 1];
    if (!opts.bars && prev && pt[0] - prev[0] > 20 * 60_000) data.push([prev[0] + 60_000, null]);
    data.push(pt);
  });
  const range = opts.max !== undefined ? { min: 0, max: opts.max } : bounds(opts.points.map((pt) => pt[1]));
  return {
    ...base(p),
    grid: { left: 34, right: 12, top: 12, bottom: 22 },
    xAxis: {
      type: "time",
      min: opts.start,
      max: opts.end,
      axisLine: { show: false },
      axisTick: { show: false },
      splitLine: { show: false },
      axisLabel: { color: p.muted, fontSize: 11, formatter: (v: number) => hhmm(v), hideOverlap: true },
    },
    yAxis: axisY(p, opts.bars ? { scale: false, min: 0 } : range),
    tooltip: {
      ...(base(p).tooltip as object),
      formatter: (params: unknown) => {
        const first = (Array.isArray(params) ? params[0] : params) as { value: [number, number | null] };
        const [at, v] = first.value;
        const label = opts.bars ? `${hhmm(at)}–${hhmm(at + 15 * 60_000)}` : hhmm(at);
        return `${label}<br/><b>${v === null ? "—" : v.toLocaleString("he-IL")}</b> ${opts.unit}`;
      },
    },
    series: [
      opts.bars
        ? { id: "main", type: "bar", data, barMaxWidth: 8, itemStyle: { color: barFill(), borderRadius: [4, 4, 0, 0] } }
        : {
            ...glowLine({ id: "main", time: true, xs: data.map((d) => d[0]), values: data.map((d) => d[1]), color: opts.color, floor: range.min, smooth: 0.25, width: 2.5 }),
            ...(opts.restLine
              ? { markArea: { silent: true, data: [[{ yAxis: opts.restLine - 0.25, itemStyle: { color: p.cream, opacity: 0.35 } }, { yAxis: opts.restLine + 0.25 }]] } }
              : {}),
          },
    ],
  };
}
