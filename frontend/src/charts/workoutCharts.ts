/**
 * The four charts of the workouts tab, as ECharts options built from the
 * API's numbers and the page's palette. Pure functions: data in, option out.
 */

import { SPORTS } from "../sports";
import { bounds, base, glowLine, type Palette } from "./Chart";
import type { ChartOption } from "./echarts";

export type HoursBucket = { start: string } & Record<string, number | string>;
export type LoadDay = { date: string; load: number; fitness: number; fatigue: number; form: number };
export type CalendarDay = { date: string; load: number };

const HEB_DAYS = ["א׳", "ב׳", "ג׳", "ד׳", "ה׳", "ו׳", "ש׳"];
const HEB_MONTHS = ["ינו׳", "פבר׳", "מרץ", "אפר׳", "מאי", "יוני", "יולי", "אוג׳", "ספט׳", "אוק׳", "נוב׳", "דצמ׳"];

const parse = (iso: string) => new Date(`${iso}T00:00:00`);
const dayMonth = (iso: string) => {
  const d = parse(iso);
  return `${d.getDate()}.${d.getMonth() + 1}`;
};

/** Axis labels that read naturally for each period length. */
function bucketLabel(iso: string, kind: string): string {
  const d = parse(iso);
  if (kind === "week") return HEB_DAYS[d.getDay()];
  if (kind === "month") return String(d.getDate());
  return HEB_MONTHS[d.getMonth()];
}

const axisLine = { show: false };
const splitLine = (p: Palette) => ({ lineStyle: { color: p.line } });

/** Hatching on the shades that sit next to a similar one, so a sport is never told by color alone. */
const DECALS: Record<string, object> = {
  cycling: { symbol: "rect", dashArrayX: [1, 0], dashArrayY: [2, 5], rotation: -Math.PI / 4, color: "rgba(0,0,0,0.35)" },
  walking: { symbol: "circle", dashArrayX: [[4, 4], [0, 4, 4, 0]], dashArrayY: [4, 0], symbolSize: 0.6, color: "rgba(0,0,0,0.4)" },
};

export function hoursBySport(p: Palette, buckets: HoursBucket[], kind: string, hidden: string[] = []): ChartOption {
  const labels = buckets.map((b) => bucketLabel(b.start, kind));
  return {
    ...base(p),
    grid: { left: 32, right: 8, top: 10, bottom: 24 },
    xAxis: {
      type: "category",
      data: labels,
      axisLine: axisLine,
      axisTick: { show: false },
      // A year has 53 weekly columns: label only the first week of each month.
      axisLabel: {
        color: p.muted,
        fontSize: kind === "year" ? 10 : 11,
        hideOverlap: true,
        interval:
          kind === "year"
            ? (i: number) => i > 0 && labels[i] !== labels[i - 1]
            : kind === "month"
              ? (i: number) => i % 5 === 0
              : 0,
      },
    },
    // No axis name: the card's title already says these are hours.
    yAxis: { type: "value", axisLabel: { color: p.muted, fontSize: 11 }, splitLine: splitLine(p) },
    tooltip: {
      ...(base(p).tooltip as object),
      axisPointer: { type: "shadow" },
      valueFormatter: (v: unknown) => (typeof v === "number" && v > 0 ? `${v.toFixed(1)} ש׳` : "—"),
    },
    series: SPORTS.filter((s) => !hidden.includes(s.key)).map((sport) => ({
      id: sport.key,
      name: sport.label,
      type: "bar",
      stack: "hours",
      barMaxWidth: 22,
      itemStyle: { color: p.sport[sport.key], decal: DECALS[sport.key], borderColor: p.card, borderWidth: 1, borderRadius: 3 },
      data: buckets.map((b) => Number(b[sport.key]) || 0),
    })),
  };
}

export function fitnessFatigue(p: Palette, days: LoadDay[], hidden: string[] = []): ChartOption {
  const range = bounds(days.flatMap((d) => [d.fitness, d.fatigue]));
  const xs = days.map((d) => d.date);
  return {
    ...base(p),
    grid: { left: 32, right: 12, top: 12, bottom: 24 },
    xAxis: {
      type: "category",
      data: days.map((d) => d.date),
      boundaryGap: false,
      axisLine: axisLine,
      axisTick: { show: false },
      axisLabel: { color: p.muted, fontSize: 11, formatter: dayMonth, hideOverlap: true },
    },
    yAxis: { type: "value", ...range, axisLabel: { color: p.muted, fontSize: 11 }, splitLine: splitLine(p) },
    tooltip: { ...(base(p).tooltip as object), valueFormatter: (v: unknown) => Number(v).toFixed(1) },
    series: [
      ...(hidden.includes("fitness") ? [] : [glowLine({ id: "fitness", name: "כושר", xs, values: days.map((d) => d.fitness), color: p.sport.running, floor: range.min })]),
      ...(hidden.includes("fatigue") ? [] : [glowLine({ id: "fatigue", name: "עייפות", xs, values: days.map((d) => d.fatigue), color: p.orange, floor: range.min, width: 1.8, area: false, dot: false, dashed: true })]),
    ],
  };
}

/** Below -30 is the high-risk line - those bars turn red. */
export const FORM_RISK = -30;

export function form(p: Palette, days: LoadDay[]): ChartOption {
  return {
    ...base(p),
    grid: { left: 32, right: 8, top: 12, bottom: 24 },
    xAxis: {
      type: "category",
      data: days.map((d) => d.date),
      axisLine: axisLine,
      axisTick: { show: false },
      axisLabel: { color: p.muted, fontSize: 11, formatter: dayMonth, hideOverlap: true },
    },
    yAxis: { type: "value", axisLabel: { color: p.muted, fontSize: 11 }, splitLine: splitLine(p) },
    tooltip: {
      ...(base(p).tooltip as object),
      axisPointer: { type: "shadow" },
      valueFormatter: (v: unknown) => Number(v).toFixed(1),
    },
    series: [
      {
        id: "form",
        name: "Form",
        type: "bar",
        barMaxWidth: 10,
        data: days.map((d) => ({
          value: d.form,
          itemStyle: {
            color: d.form < FORM_RISK ? p.bad : d.form >= 0 ? p.sport.swimming : p.accent,
            borderRadius: d.form >= 0 ? [3, 3, 0, 0] : [0, 0, 3, 3],
          },
        })),
        markLine: {
          silent: true,
          symbol: "none",
          lineStyle: { color: p.bad, type: "dashed", width: 1 },
          label: { color: p.bad, fontSize: 10, formatter: "-30" },
          data: [{ yAxis: FORM_RISK }],
        },
      },
    ],
  };
}

export function yearCalendar(p: Palette, start: string, end: string, days: CalendarDay[], width: number): ChartOption {
  const max = Math.max(60, ...days.map((d) => d.load));
  // 53 week columns across whatever width the phone has.
  const cell = Math.max(12, Math.floor((width - 24) / 54));
  return {
    tooltip: {
      ...(base(p).tooltip as object),
      trigger: "item",
      textStyle: { color: p.text, fontSize: 12 },
      formatter: (params: unknown) => {
        const [date, load] = (params as { value: [string, number] }).value;
        return `${dayMonth(date)}: עומס ${load}`;
      },
    },
    visualMap: {
      show: false,
      min: 0,
      max,
      inRange: { color: [p.skeleton, p.heatLo, p.orange] },
    },
    calendar: {
      range: [start, end],
      top: 18,
      left: 12,
      right: 12,
      cellSize: [cell, cell],
      orient: "horizontal",
      splitLine: { show: false },
      itemStyle: { color: "transparent", borderColor: p.card, borderWidth: 1.5 },
      yearLabel: { show: false },
      dayLabel: { show: false },
      monthLabel: { color: p.muted, fontSize: 10, nameMap: HEB_MONTHS, margin: 4 },
    },
    series: [{ type: "heatmap", coordinateSystem: "calendar", data: days.map((d) => [d.date, d.load]) }],
  };
}
