/**
 * One place that says how each metric is scaled: what values are possible at
 * all, and how small a change the axis may blow up. Every chart takes its y
 * axis from here, so the same metric looks the same on every screen.
 */

export type Scale = {
  /** The possible values. The axis never goes past them, and a reading outside is dropped. */
  limit: [number, number];
  /** Always drawn whole, whatever the readings are. */
  whole?: boolean;
  /** The axis covers at least this much, so a change of one beat isn't drawn as a cliff. */
  span?: number;
  /** Always inside the axis. */
  include?: number[];
  /** Round steps for the labels; the default is 1, 2, 5, 10, 20, 50... */
  steps?: number[];
};

const ANY = Number.POSITIVE_INFINITY;
/** Seconds: a clock has no round 50. */
const CLOCK_STEPS = [5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600];

export const SCALES = {
  spo2: { limit: [0, 100], include: [90, 100] },
  body_battery_high: { limit: [0, 100], whole: true, steps: [25] },
  avg_stress_level: { limit: [0, 100], whole: true, steps: [25] },
  sleep_score: { limit: [0, 100], whole: true, steps: [25] },
  heart: { limit: [0, 300], span: 40, steps: [10, 20, 40, 60] },
  resting_heart_rate: { limit: [0, 300], span: 15 },
  avg_hrv: { limit: [0, ANY], span: 30 },
  respiration: { limit: [0, ANY], span: 6 },
  intensity_minutes: { limit: [0, ANY], include: [0, 30] },
  steps: { limit: [0, ANY], include: [0, 100] },
  load: { limit: [0, ANY], include: [0, 10] },
  /** 0 and -30 are the two lines Form is read against. */
  form: { limit: [-ANY, ANY], include: [-40, 10] },
  vo2max: { limit: [0, 100], span: 6 },
  pace: { limit: [0, ANY], span: 60, steps: CLOCK_STEPS },
  speed: { limit: [0, ANY], span: 10 },
  elevation: { limit: [-ANY, ANY], span: 30 },
  cadence: { limit: [0, ANY], span: 40 },
  power: { limit: [0, ANY], include: [0, 100] },
  swolf: { limit: [0, ANY], span: 15 },
  length: { limit: [0, ANY], include: [0, 30], steps: CLOCK_STEPS },
} satisfies Record<string, Scale>;

export type ScaleKey = keyof typeof SCALES;
export type Axis = { min: number; max: number; interval: number };

const scaleOf = (key: ScaleKey): Scale => SCALES[key];

const reported = new Set<string>();

/** The reading, or null when it can't be true. Said once in the console, to tell our fault from Garmin's. */
export function possible(key: ScaleKey, value: number | null | undefined): number | null {
  if (value === null || value === undefined || !Number.isFinite(value)) return null;
  const [lo, hi] = scaleOf(key).limit;
  if (value >= lo && value <= hi) return value;
  if (!reported.has(key)) {
    reported.add(key);
    console.warn(`Impossible ${key} reading left out of the chart: ${value}`);
  }
  return null;
}

const round = (v: number) => Number(v.toPrecision(12));

function stepFor(span: number, steps: number[] | undefined, ticks: number): number {
  const rough = span / ticks;
  if (steps) return steps.find((s) => s >= rough * 0.999) ?? Math.ceil(rough / steps[steps.length - 1]) * steps[steps.length - 1];
  const power = 10 ** Math.floor(Math.log10(rough));
  return round((([1, 2, 5, 10].find((m) => m * power >= rough * 0.999)) ?? 10) * power);
}

/** An axis of round, evenly spaced labels around the readings, inside the metric's limits. */
export function axisFor(scale: ScaleKey | Scale, values: (number | null | undefined)[], ticks = 4): Axis {
  const s = typeof scale === "string" ? scaleOf(scale) : scale;
  const [low, high] = s.limit;
  const real = [...values.filter((v): v is number => typeof v === "number" && v >= low && v <= high), ...(s.include ?? [])];
  let lo = real.length ? Math.min(...real) : Number.isFinite(low) ? low : 0;
  let hi = real.length ? Math.max(...real) : lo + (s.span ?? 1);
  if (s.whole) [lo, hi] = [low, high];
  const missing = (s.span ?? 0) - (hi - lo);
  if (missing > 0) [lo, hi] = [lo - missing / 2, hi + missing / 2];
  if (hi === lo) hi = lo + 1;
  // Moved back inside the limits rather than cut, so the span is kept.
  if (lo < low) [lo, hi] = [low, hi + (low - lo)];
  if (hi > high) [lo, hi] = [Math.max(low, lo - (hi - high)), high];
  const interval = stepFor(hi - lo, s.steps, ticks);
  return {
    min: Math.max(low, round(Math.floor(round(lo / interval)) * interval)),
    max: Math.min(high, round(Math.ceil(round(hi / interval)) * interval)),
    interval,
  };
}

/** A predicted finish: at least 4% of the time itself, so 5 km and a marathon are drawn alike. */
export const raceScale = (seconds: number[]): Scale => ({
  limit: [0, ANY], span: Math.max(60, 0.04 * Math.max(...seconds, 0)), steps: CLOCK_STEPS,
});

/** Round labels along a workout: metres, or seconds. */
export const alongStep = (total: number, byDistance: boolean): number =>
  stepFor(total, byDistance ? [100, 200, 500, 1000, 2000, 5000, 10000, 20000, 50000] : [60, 120, 300, 600, 900, 1800, 3600], 6);
