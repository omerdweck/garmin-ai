/**
 * Charts of one workout. The x axis is distance when the workout has it
 * (runs, rides), time otherwise; every chart of a workout shares the same
 * axis and the same ECharts group, so touching one moves the pointer on all
 * of them - and on the map.
 */

import { alpha, base, glowLine, vertical, type Palette } from "./Chart";
import type { ChartOption } from "./echarts";
import { alongStep, axisFor, possible, type ScaleKey } from "./scales";

export type Points = {
  t: (number | null)[]; d: (number | null)[]; hr: (number | null)[]; speed: (number | null)[];
  elev: (number | null)[]; cad: (number | null)[]; power: (number | null)[];
  lat: (number | null)[]; lon: (number | null)[];
};

export const CHART_GROUP = "activity";

/** Up to here the distance reads better in metres: a swim, not a run. */
const METRES_UP_TO = 3000;

export function xAxisOf(points: Points): { values: number[]; label: (v: number) => string; byDistance: boolean } {
  const total = points.d.at(-1) ?? 0;
  const byDistance = total > 500;
  // A sample without a position stays where the last one was.
  let last = 0;
  const values = (byDistance ? points.d : points.t).map((v) => (last = Math.max(last, v ?? last)));
  return {
    values,
    byDistance,
    // With the unit: metres, kilometres, or minutes into the workout.
    label: !byDistance ? (v) => `${Math.floor(v / 60)}′`
      : total <= METRES_UP_TO ? (v) => `${Math.round(v)} m`
      : (v) => `${+(v / 1000).toFixed(2)} km`,
  };
}

/** The sample nearest to a place on the x axis: the axis is metres or seconds, not sample numbers. */
export function sampleAt(xs: number[], at: number): number {
  let lo = 0;
  let hi = xs.length - 1;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (xs[mid] < at) lo = mid + 1;
    else hi = mid;
  }
  return lo > 0 && at - xs[lo - 1] < xs[lo] - at ? lo - 1 : lo;
}

/** Seconds per km from metres per second; standing still is a gap, not a 40-minute km. */
export const paceOf = (speed: number | null) => (speed && speed > 0.8 ? 1000 / speed : null);

export type Series = { scale: ScaleKey; values: (number | null)[]; format: (v: number) => string; area?: boolean; /** Small is better (pace): draw it upwards. */ inverse?: boolean };

export function metricChart(p: Palette, points: Points, series: Series): ChartOption {
  const x = xAxisOf(points);
  const values = series.values.map((v) => possible(series.scale, v));
  const range = axisFor(series.scale, values, 3);
  const line = glowLine({
    id: "metric", time: true, xs: x.values, values, color: p.orange, floor: range.min,
    smooth: 0.3, width: 2.2, area: series.area !== false, dot: false,
  });
  const total = x.values[x.values.length - 1] ?? 0;
  return {
    ...base(p),
    grid: { left: 40, right: 10, top: 10, bottom: 22 },
    xAxis: {
      type: "value",
      min: 0,
      max: total || 1,
      interval: alongStep(total || 1, x.byDistance),
      splitLine: { show: false },
      position: "bottom",
      axisLine: { onZero: false, show: false },
      axisTick: { show: false },
      axisLabel: { color: p.muted, fontSize: 10, formatter: (v: number) => x.label(v), hideOverlap: true, showMaxLabel: false },
    },
    yAxis: {
      type: "value",
      inverse: series.inverse,
      ...range,
      axisLine: { show: false },
      axisTick: { show: false },
      axisLabel: { color: p.muted, fontSize: 10, formatter: (v: number) => series.format(v) },
      splitLine: { lineStyle: { color: p.line } },
    },
    tooltip: {
      ...(base(p).tooltip as object),
      formatter: (params: unknown) => {
        const [along, value] = (params as { value: [number, number | null] }[])[0].value;
        const at = `<bdi dir="ltr">${x.label(along)}</bdi>`;
        return value == null ? at : `${at}<br/><b>${series.format(value)}</b>`;
      },
    },
    series: [{ ...line, ...(line.areaStyle && series.inverse ? { areaStyle: { color: vertical(alpha(p.orange, 0.45), alpha(p.orange, 0)), origin: "end" } } : {}) }],
  };
}

export type Length = { index: number; seconds: number | null; meters: number | null; stroke: string | null; strokes: number | null; swolf: number | null };

export const STROKE_LABEL: Record<string, string> = {
  freestyle: "חתירה", backstroke: "גב", breaststroke: "חזה", butterfly: "פרפר", drill: "תרגיל", mixed: "מעורב", im: "מעורב",
};
/** One color a stroke; the legend beside the chart names them. */
export const STROKE_COLOR: Record<string, string> = {
  freestyle: "#1ba39c", backstroke: "#3b6fe0", breaststroke: "#e0a21b", butterfly: "#e8572a", drill: "#9aa0a6", mixed: "#7b5cd6", im: "#7b5cd6",
};

const lengthAxes = (p: Palette, lengths: Length[]) => ({
  grid: { left: 36, right: 10, top: 12, bottom: 22 },
  xAxis: { type: "category", data: lengths.map((l) => l.index), axisTick: { show: false }, axisLine: { show: false }, axisLabel: { color: p.muted, fontSize: 10, hideOverlap: true } },
});

/** Pool lengths: a bar per length, its time, coloured by stroke. */
export function lengthsChart(p: Palette, lengths: Length[]): ChartOption {
  return {
    ...base(p),
    ...lengthAxes(p, lengths),
    yAxis: { type: "value", ...axisFor("length", lengths.map((l) => l.seconds)), axisLabel: { color: p.muted, fontSize: 10, formatter: (v: number) => `${v}″` }, splitLine: { lineStyle: { color: p.line } } },
    tooltip: { ...(base(p).tooltip as object), axisPointer: { type: "shadow" } },
    series: [{
      id: "time", name: "זמן", type: "bar", barMaxWidth: 12,
      data: lengths.map((l) => ({ value: l.seconds, itemStyle: { color: STROKE_COLOR[l.stroke ?? ""] ?? p.orange, borderRadius: [3, 3, 0, 0] } })),
    }],
  };
}

/** SWOLF per length, on a chart of its own: it is a score, not seconds. */
export function swolfChart(p: Palette, lengths: Length[]): ChartOption {
  const values = lengths.map((l) => l.swolf);
  const range = axisFor("swolf", values, 3);
  return {
    ...base(p),
    ...lengthAxes(p, lengths),
    yAxis: { type: "value", ...range, axisLabel: { color: p.muted, fontSize: 10 }, splitLine: { lineStyle: { color: p.line } } },
    series: [glowLine({ id: "swolf", name: "SWOLF", xs: lengths.map((l) => l.index), values, color: p.orange, floor: range.min, width: 2.2, dot: false })],
  };
}
