/**
 * The promises the charts make, checked on the real chart code: an axis never
 * passes what is possible for its metric, never hides a real reading, and
 * time always runs left to right with every day in its place.
 *
 * Run with `npm test`. Vite loads the TypeScript; nothing else is needed.
 */
import assert from "node:assert/strict";
import { after, before, test } from "node:test";
import { createServer } from "vite";

let vite, scales, health, workouts, activity, explanations;

before(async () => {
  vite = await createServer({ server: { middlewareMode: true, hmr: false, ws: false }, appType: "custom", logLevel: "error", optimizeDeps: { noDiscovery: true } });
  const load = (path) => vite.ssrLoadModule(path);
  scales = await load("/src/charts/scales.ts");
  health = await load("/src/charts/healthCharts.ts");
  workouts = await load("/src/charts/workoutCharts.ts");
  activity = await load("/src/charts/activityCharts.ts");
  explanations = await load("/src/explanations.ts");
  // `possible` says once what it dropped; here that is the point of the test.
  console.warn = () => {};
});
after(() => vite.close());

const color = "#f07b3f";
const palette = {
  text: color, muted: color, line: color, card: color, skeleton: color, accent: color, orange: color, heatLo: color, bad: color, warn: color,
  sport: { running: color, cycling: color, swimming: color, strength: color, walking: color, other: color },
};

/** The same "random" numbers on every run, so a failure can be repeated. */
function* numbers(seed) {
  let x = seed;
  for (;;) yield (x = (x * 48271) % 2147483647) / 2147483647;
}

/** Ordinary readings of each metric: the space the random sets are drawn from. */
const TYPICAL = {
  spo2: [80, 100], body_battery_high: [0, 100], avg_stress_level: [0, 100], sleep_score: [0, 100], heart: [35, 210],
  resting_heart_rate: [35, 90], avg_hrv: [10, 180], respiration: [8, 25], intensity_minutes: [0, 300], steps: [0, 40000],
  load: [0, 200], form: [-70, 50], vo2max: [20, 85], pace: [150, 900], speed: [0, 70], elevation: [-400, 3000],
  cadence: [0, 220], power: [0, 1200], swolf: [20, 90], length: [12, 120],
};

function checkAxis(key, axis, values, say) {
  const s = scales.SCALES[key];
  const [low, high] = s.limit;
  for (const v of [axis.min, axis.max, axis.interval]) assert.ok(Number.isFinite(v), `${say}: not a number`);
  assert.ok(axis.min >= low && axis.max <= high, `${say}: the axis ${axis.min}..${axis.max} passes ${low}..${high}`);
  assert.ok(axis.max > axis.min && axis.interval > 0, `${say}: an empty axis`);
  for (const v of values) if (typeof v === "number" && v >= low && v <= high) assert.ok(v >= axis.min - 1e-9 && v <= axis.max + 1e-9, `${say}: ${v} is outside ${axis.min}..${axis.max}`);
  if (s.span) assert.ok(axis.max - axis.min >= s.span - 1e-9, `${say}: narrower than ${s.span}`);
  for (const v of s.include ?? []) assert.ok(v >= axis.min && v <= axis.max, `${say}: ${v} should always show`);
  if (s.whole) assert.deepEqual([axis.min, axis.max], [low, high], `${say}: should be drawn whole`);
  for (const end of [axis.min, axis.max]) {
    const steps = end / axis.interval;
    assert.ok(end === low || end === high || Math.abs(steps - Math.round(steps)) < 1e-6, `${say}: ${end} is not on a step of ${axis.interval}`);
  }
  const labels = (axis.max - axis.min) / axis.interval;
  assert.ok(labels <= 8, `${say}: ${labels} labels crowd the axis`);
}

test("every metric has ordinary values to be tested with", () => {
  assert.deepEqual(Object.keys(TYPICAL).sort(), Object.keys(scales.SCALES).sort());
});

test("no axis passes its metric's limits or hides a reading", () => {
  for (const [key, [from, to]] of Object.entries(TYPICAL)) {
    const next = numbers(key.length * 7919 + from + 1000);
    const random = () => from + next.next().value * (to - from);
    const sets = {
      empty: [], "one day": [random()], constant: Array(7).fill(to), low: [from], high: [to], zero: [0, 0],
      "missing days": [null, random(), undefined, random(), null],
      impossible: [random(), -1e6, 1e9, Number.NaN],
    };
    for (let i = 0; i < 400; i++) {
      const middle = random();
      const width = (next.next().value ** 3) * (to - from);
      sets[`random ${i}`] = Array.from({ length: 1 + Math.floor(next.next().value * 30) }, () =>
        Math.min(to, Math.max(from, middle + (next.next().value - 0.5) * width)));
    }
    for (const [name, values] of Object.entries(sets)) {
      for (const ticks of [3, 4]) {
        // An open-ended metric has no impossible values, only impossible-looking ones.
        const kept = name === "impossible" ? values.map((v) => (v > to || v < from ? null : v)) : values;
        checkAxis(key, scales.axisFor(key, kept, ticks), kept, `${key}, ${name}`);
      }
    }
  }
});

test("the cases that started this", () => {
  const { axisFor, possible } = scales;
  assert.deepEqual(axisFor("spo2", [95, 100]).max, 100);
  assert.equal(axisFor("spo2", [95, 100]).min, 90);
  assert.deepEqual([axisFor("body_battery_high", [40, 100]).min, axisFor("body_battery_high", [40, 100]).max], [0, 100]);
  const rest = axisFor("resting_heart_rate", [46, 47]);
  assert.ok(rest.max - rest.min >= 15);
  assert.equal(axisFor("intensity_minutes", [0, 12]).min, 0);
  assert.equal(possible("spo2", 101), null);
  assert.equal(possible("spo2", 100), 100);
  assert.equal(possible("heart", -1), null);
  assert.equal(possible("steps", Number.NaN), null);
});

const day = (n) => `2026-03-${String(n).padStart(2, "0")}`;
const rising = (xs) => xs.every((x, i) => i === 0 || x > xs[i - 1]);

test("a daily chart: inside the limits, every day in its place, an impossible day not drawn", () => {
  for (const [key, [from, to]] of Object.entries(TYPICAL)) {
    for (const year of [false, true]) {
      const option = health.metricLine(palette, {
        metric: key, start: day(1), end: day(10), color, year, unit: "", alerts: [],
        days: [[day(2), from], [day(3), to], [day(9), (from + to) / 2]], band: { mean: (from + to) / 2, low: from - 5, high: to + 5 },
      });
      checkAxis(key, option.yAxis, [from, to], `metricLine ${key}`);
      assert.equal(option.xAxis.data.length, 10, "a day without a reading lost its place");
      assert.ok(rising(option.xAxis.data) && !option.xAxis.inverse, "time does not run left to right");
    }
  }
  const spo2 = health.metricLine(palette, { metric: "spo2", start: day(1), end: day(3), color, year: false, unit: "%", alerts: [], band: null, days: [[day(1), 97], [day(2), 140], [day(3), 98]] });
  assert.deepEqual(spo2.series.find((s) => s.id === "main").data, [97, null, 98]);
});

test("a year in race predictions and VO2max: time apart is room apart", () => {
  const days = [["2026-01-01", 1500], ["2026-01-02", 1490], ["2026-06-01", 1400]];
  for (const option of [health.raceTrend(palette, days, color), health.vo2Trend(palette, days.map(([d], i) => [d, 48 + i]), color)]) {
    assert.equal(option.xAxis.type, "time");
    const xs = option.series[0].data.map((d) => d[0]);
    assert.ok(rising(xs) && !option.xAxis.inverse);
    assert.ok(xs[2] - xs[1] > 100 * (xs[1] - xs[0]), "five months drawn like a day");
    const ticks = option.xAxis.axisLabel.customValues;
    assert.ok(ticks.length && ticks.every((t) => t >= option.xAxis.min && t <= option.xAxis.max && new Date(t).getDate() === 1));
  }
  const race = health.raceTrend(palette, days, color);
  assert.equal(race.yAxis.inverse, true, "faster should be higher");
  assert.ok(race.yAxis.min <= 1400 && race.yAxis.max >= 1500);
  assert.equal(health.vo2Trend(palette, [["2026-01-01", 50]], color).yAxis.max - health.vo2Trend(palette, [["2026-01-01", 50]], color).yAxis.min >= 6, true);
});

test("one day, hour by hour: a watch off the wrist is a gap", () => {
  const start = new Date("2026-03-01T00:00:00").getTime();
  const at = (minutes) => start + minutes * 60_000;
  const option = health.dayLine(palette, { points: [[at(0), 60], [at(5), 62], [at(300), 999], [at(305), 70]], start, end: at(1440), color, unit: "", metric: "heart" });
  const data = option.series[0].data;
  assert.ok(data.some((d) => d[1] === null), "the gap is drawn over");
  assert.ok(!data.some((d) => d[1] === 999), "an impossible reading is drawn");
  checkAxis("heart", option.yAxis, [60, 70], "dayLine");
  assert.deepEqual([option.xAxis.min, option.xAxis.max], [start, at(1440)]);
});

test("a workout: along real metres, and pace drawn upwards", () => {
  const n = 40;
  // Fast, then slow: samples close together in metres but not in time.
  const d = Array.from({ length: n }, (_, i) => (i < 20 ? i * 100 : 1900 + (i - 19) * 20));
  const points = { t: d.map((_, i) => i * 30), d, hr: d.map(() => 150), speed: d.map(() => 3), elev: d.map(() => -5), cad: d.map(() => 170), power: d.map(() => 0), lat: d.map(() => null), lon: d.map(() => null) };
  for (const [scale, values, inverse] of [["heart", points.hr], ["pace", points.speed.map(activity.paceOf), true], ["elevation", points.elev], ["cadence", points.cad], ["power", points.power]]) {
    const option = activity.metricChart(palette, points, { scale, values, format: String, inverse });
    checkAxis(scale, option.yAxis, values, `workout ${scale}`);
    assert.deepEqual(option.series[0].data.map((p) => p[0]), d, "samples are not at their metres");
    assert.equal(Boolean(option.yAxis.inverse), Boolean(inverse));
    assert.ok(!option.xAxis.inverse);
  }
  const lengths = [1, 2, 3].map((index) => ({ index, seconds: 28 + index, meters: 25, stroke: "freestyle", strokes: 14, swolf: 42 + index }));
  checkAxis("length", activity.lengthsChart(palette, lengths).yAxis, [31], "lengths");
  checkAxis("swolf", activity.swolfChart(palette, lengths).yAxis, [45], "swolf");
});

test("fitness and Form: from zero, with the two lines Form is read against", () => {
  for (const values of [[], [5], [-12, 8], [-55, 30]]) {
    const days = values.map((form, i) => ({ date: day(i + 1), load: 0, fitness: 40 + i, fatigue: 50, form }));
    checkAxis("form", workouts.form(palette, days).yAxis, values, "form");
    const fitness = workouts.fitnessFatigue(palette, days).yAxis;
    checkAxis("load", fitness, days.map((d) => d.fitness), "fitness");
    assert.equal(fitness.min, 0);
  }
});

test("every explanation says what, how and how to read", () => {
  for (const [key, text] of Object.entries(explanations.EXPLANATIONS)) {
    for (const part of ["title", "what", "how", "read"]) assert.ok(text[part]?.trim(), `${key} has no ${part}`);
  }
});
