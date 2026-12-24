import { useEffect, useRef, useState } from "react";
import { reducedMotion } from "../hooks/useCountUp";
import { echarts, type ChartOption } from "./echarts";

/** The page's current colors, read from the CSS tokens in theme.css. */
export type Palette = {
  text: string;
  muted: string;
  line: string;
  card: string;
  skeleton: string;
  accent: string;
  orange: string;
  /** Heat maps go from this up to the accent. */
  heatLo: string;
  bad: string;
  warn: string;
  sport: Record<string, string>;
};

function readPalette(): Palette {
  const css = getComputedStyle(document.documentElement);
  const v = (name: string) => css.getPropertyValue(name).trim();
  return {
    text: v("--text"),
    muted: v("--muted"),
    line: v("--line"),
    card: v("--card"),
    skeleton: v("--skeleton"),
    accent: v("--accent"),
    warn: v("--warn"),
    orange: v("--orange"),
    heatLo: v("--heat-lo"),
    bad: v("--bad"),
    sport: {
      running: v("--sport-running"),
      cycling: v("--sport-cycling"),
      swimming: v("--sport-swimming"),
      strength: v("--sport-strength"),
      walking: v("--sport-walking"),
      other: v("--sport-other"),
    },
  };
}

/** Re-reads the palette whenever light and dark switch (main.tsx sets data-theme). */
function usePalette(): Palette {
  const [palette, setPalette] = useState(readPalette);
  useEffect(() => {
    const observer = new MutationObserver(() => setPalette(readPalette()));
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return () => observer.disconnect();
  }, []);
  return palette;
}

/**
 * One ECharts chart. `build` turns the palette into the chart's option, so
 * every chart repaints itself on a theme change.
 *
 * Wrapped in dir="ltr": time runs left to right even on a Hebrew page.
 */
export function Chart({ build, height, group, onPointer, label }: {
  build: (p: Palette) => ChartOption;
  /** Pixels, or "fill": what a flex column leaves. */
  height: number | "fill";
  /** Charts in one group move their pointers together (the workout page). */
  group?: string;
  /** The data index under the pointer, or null when it leaves. */
  onPointer?: (index: number | null, axisValue: number | null) => void;
  /** What a screen reader says instead of the canvas. */
  label?: string;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const chart = useRef<ReturnType<typeof echarts.init> | null>(null);
  const palette = usePalette();

  useEffect(() => {
    if (!ref.current) return;
    const instance = echarts.init(ref.current, undefined, { renderer: "canvas" });
    chart.current = instance;
    if (group) {
      instance.group = group;
      echarts.connect(group);
    }
    const observer = new ResizeObserver(() => instance.resize());
    observer.observe(ref.current);
    return () => {
      observer.disconnect();
      instance.dispose();
      chart.current = null;
    };
  }, []);

  useEffect(() => {
    // Merged by series id, so a new range moves the line that is already there
    // instead of starting over; replaceMerge drops series that are gone.
    const option = build(palette);
    chart.current?.setOption(reducedMotion() ? { ...option, animation: false } : option, { replaceMerge: ["series", "xAxis", "yAxis"] });
  }, [build, palette]);

  // Latest callback in a ref, so the listener is attached once.
  const pointer = useRef(onPointer);
  pointer.current = onPointer;
  useEffect(() => {
    const instance = chart.current;
    if (!instance || !onPointer) return;
    const move = (event: unknown) => {
      const info = (event as { dataIndex?: number; axesInfo?: { value: number }[] });
      const index = info.dataIndex ?? (info.axesInfo?.[0] ? Number(info.axesInfo[0].value) : null);
      const at = info.axesInfo?.[0] ? Number(info.axesInfo[0].value) : null;
      pointer.current?.(Number.isFinite(index) ? (index as number) : null, at);
    };
    const leave = () => pointer.current?.(null, null);
    instance.on("updateAxisPointer", move);
    instance.on("globalout", leave);
    return () => {
      instance.off("updateAxisPointer", move);
      instance.off("globalout", leave);
    };
  }, [onPointer !== undefined]);

  return <div className="chart" dir="ltr" ref={ref} role="img" aria-label={label} style={height === "fill" ? { flex: "1 1 0", minHeight: 0, width: "100%" } : { height, width: "100%" }} />;
}

/** Defaults every chart shares: font, motion and the floating tooltip. */
export function base(p: Palette): ChartOption {
  return {
    textStyle: { fontFamily: "Heebo, system-ui, sans-serif", color: p.muted },
    animationDuration: 900,
    animationEasing: "cubicOut",
    animationDurationUpdate: 500,
    animationEasingUpdate: "cubicInOut",
    tooltip: {
      trigger: "axis",
      backgroundColor: p.card,
      borderColor: p.line,
      confine: true,
      borderRadius: 12,
      padding: [8, 12],
      extraCssText: "box-shadow: 0 8px 24px rgba(0,0,0,0.16); direction: rtl;",
      textStyle: { color: p.text, fontSize: 12 },
      axisPointer: { type: "line", lineStyle: { color: p.muted, width: 1, opacity: 0.8 }, shadowStyle: { color: alpha(p.accent, 0.1) } },
    },
  };
}

// --- the look of a line: saturated, over an area that fades out below ---------

export function alpha(hex: string, a: number): string {
  const n = parseInt(hex.slice(1), 16);
  return `rgba(${n >> 16},${(n >> 8) & 255},${n & 255},${a})`;
}

export const vertical = (from: string, to: string) => ({
  type: "linear" as const, x: 0, y: 0, x2: 0, y2: 1,
  colorStops: [{ offset: 0, color: from }, { offset: 1, color: to }],
});

/** A y axis that hugs the data with a little air, so the end dot's stem knows where the floor is. */
export function bounds(values: (number | null | undefined)[]): { min: number; max: number } {
  const real = values.filter((v): v is number => typeof v === "number");
  if (!real.length) return { min: 0, max: 1 };
  const lo = Math.min(...real);
  const hi = Math.max(...real);
  const span = hi - lo || Math.max(1, Math.abs(hi) * 0.1);
  const step = 10 ** Math.floor(Math.log10(span)) / 2;
  const min = Math.floor((lo - span * 0.12) / step) * step;
  return { min: lo >= 0 ? Math.max(0, min) : min, max: Math.ceil((hi + span * 0.1) / step) * step };
}

/**
 * The house line: thick and smooth, its area fading down, and a dot
 * with a stem on the latest value. `xs` are the axis values of `values`.
 */
export function glowLine(opts: {
  id: string; name?: string; xs: (string | number)[]; values: (number | null)[]; color: string; floor: number;
  smooth?: number | boolean; width?: number; area?: boolean; dot?: boolean; time?: boolean; dashed?: boolean;
}): Record<string, unknown> {
  const { xs, values, color, floor, area = true, dot = true } = opts;
  let last = values.length - 1;
  while (last > 0 && values[last] === null) last--;
  const end = dot && values.length > 0 ? values[last] : null;
  return {
    id: opts.id, name: opts.name, type: "line", smooth: opts.smooth ?? 0.35, connectNulls: false,
    showSymbol: true, showAllSymbol: true, symbol: "circle",
    symbolSize: (_: unknown, at: { dataIndex: number }) => (end !== null && at.dataIndex === last ? 11 : 0),
    lineStyle: { width: opts.width ?? 3, color, cap: "round", type: opts.dashed ? [6, 5] : "solid" },
    itemStyle: { color, borderColor: "#ffffff", borderWidth: 2 },
    emphasis: { disabled: true },
    ...(area ? { areaStyle: { color: vertical(alpha(color, 0.24), alpha(color, 0)), origin: "start" } } : {}),
    markLine: {
      silent: true, symbol: "none", label: { show: false }, animation: false,
      lineStyle: { color: alpha(color, 0.55), width: 1, type: "dashed" },
      data: end === null ? [] : [[{ coord: [xs[last], end] }, { coord: [xs[last], floor] }]],
    },
    data: opts.time ? xs.map((x, i) => [x, values[i]]) : values,
  };
}
