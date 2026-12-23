/**
 * Charts of one workout. The x axis is distance when the workout has it
 * (runs, rides), time otherwise; every chart of a workout shares the same
 * axis and the same ECharts group, so touching one moves the pointer on all
 * of them - and on the map.
 */

import { alpha, barFill, base, glowLine, vertical, type Palette } from "./Chart";
import type { ChartOption } from "./echarts";

export type Points = {
  t: (number | null)[]; d: (number | null)[]; hr: (number | null)[]; speed: (number | null)[];
  elev: (number | null)[]; cad: (number | null)[]; power: (number | null)[];
  lat: (number | null)[]; lon: (number | null)[];
};

export const CHART_GROUP = "activity";

export function xAxisOf(points: Points): { values: number[]; label: (v: number) => string; byDistance: boolean } {
  const byDistance = points.d.length > 0 && (points.d.at(-1) ?? 0) > 500;
  const values = (byDistance ? points.d : points.t).map((v) => v ?? 0);
  return {
    values,
    byDistance,
    // Kilometres, or minutes into the workout.
    label: byDistance ? (v) => (v / 1000).toFixed(v < 10000 ? 1 : 0) : (v) => `${Math.round(v / 60)}′`,
  };
}

/** Seconds per km from metres per second; standing still is a gap, not a 40-minute km. */
export const paceOf = (speed: number | null) => (speed && speed > 0.8 ? 1000 / speed : null);

export type Series = { values: (number | null)[]; format: (v: number) => string; area?: boolean; /** Small is better (pace): draw it upwards. */ inverse?: boolean };

export function metricChart(p: Palette, points: Points, series: Series): ChartOption {
  const x = xAxisOf(points);
  const present = series.values.filter((v): v is number => v !== null);
  const min = present.length ? Math.min(...present) : 0;
  const max = present.length ? Math.max(...present) : 1;
  const pad = (max - min) * 0.08 || 1;
  const line = glowLine({
    id: "metric", xs: x.values, values: series.values, color: p.orange, floor: Math.floor(min - pad),
    smooth: 0.3, width: 2.2, area: series.area !== false, dot: false,
  });
  return {
    ...base(p),
    grid: { left: 40, right: 10, top: 10, bottom: 22 },
    xAxis: {
      type: "category",
      data: x.values,
      boundaryGap: false,
      position: "bottom",
      axisLine: { onZero: false, show: false },
      axisTick: { show: false },
      axisLabel: { color: p.muted, fontSize: 10, formatter: (v: string) => x.label(Number(v)), hideOverlap: true, interval: Math.max(1, Math.floor(x.values.length / 5)) },
    },
    yAxis: {
      type: "value",
      inverse: series.inverse,
      min: Math.floor(min - pad),
      max: Math.ceil(max + pad),
      splitNumber: 3,
      axisLabel: { color: p.muted, fontSize: 10, formatter: (v: number) => series.format(v) },
      splitLine: { lineStyle: { color: "rgba(255,244,230,0.07)" } },
    },
    tooltip: {
      ...(base(p).tooltip as object),
      formatter: (params: unknown) => {
        const item = (params as { dataIndex: number; value: number | null }[])[0];
        const at = x.label(x.values[item.dataIndex]) + (x.byDistance ? ' ק"מ' : "");
        return item.value == null ? at : `${at}<br/><b>${series.format(item.value)}</b>`;
      },
    },
    series: [{ ...line, ...(line.areaStyle && series.inverse ? { areaStyle: { color: vertical(alpha(p.orange, 0.45), alpha(p.orange, 0)), origin: "end" } } : {}) }],
  };
}

export type Length = { index: number; seconds: number | null; meters: number | null; stroke: string | null; strokes: number | null; swolf: number | null };

export const STROKE_LABEL: Record<string, string> = {
  freestyle: "חתירה", backstroke: "גב", breaststroke: "חזה", butterfly: "פרפר", drill: "תרגיל", mixed: "מעורב", im: "מעורב",
};
/** The chart tells strokes apart by shade and pattern; the legend beside it names them. */
export const STROKE_COLOR: Record<string, string> = {
  freestyle: "#ff6a1a", backstroke: "#f3e3d3", breaststroke: "#8f4a22", butterfly: "#ffb37e", drill: "#8b8078", mixed: "#c9a58c", im: "#c9a58c",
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
    yAxis: { type: "value", axisLabel: { color: p.muted, fontSize: 10, formatter: (v: number) => `${v}″` }, splitLine: { lineStyle: { color: "rgba(255,244,230,0.07)" } } },
    tooltip: { ...(base(p).tooltip as object), axisPointer: { type: "shadow" } },
    series: [{
      id: "time", name: "זמן", type: "bar", barMaxWidth: 12,
      data: lengths.map((l) => ({ value: l.seconds, itemStyle: { color: STROKE_COLOR[l.stroke ?? ""] ?? barFill(), borderRadius: [3, 3, 0, 0] } })),
    }],
  };
}

/** SWOLF per length, on a chart of its own: it is a score, not seconds. */
export function swolfChart(p: Palette, lengths: Length[]): ChartOption {
  const values = lengths.map((l) => l.swolf);
  const real = values.filter((v): v is number => v !== null);
  const floor = real.length ? Math.floor(Math.min(...real) - 4) : 0;
  return {
    ...base(p),
    ...lengthAxes(p, lengths),
    yAxis: { type: "value", min: floor, axisLabel: { color: p.muted, fontSize: 10 }, splitNumber: 3, splitLine: { lineStyle: { color: "rgba(255,244,230,0.07)" } } },
    series: [glowLine({ id: "swolf", name: "SWOLF", xs: lengths.map((l) => l.index), values, color: p.orange, floor, width: 2.2, dot: false })],
  };
}
