/**
 * A stand-in for the backend with invented data, for looking at the screens
 * without an account: `npm run mock`, then `npm run dev`.
 *
 * Open /api/__mock?sex=f (m, f, n) or /api/__mock?state=empty (full, empty,
 * error) to change what every screen gets from then on. Also ?garmin=0 (not
 * connected yet), ?login=0 (logged out) and ?admin=1 (the owner's dashboard).
 */
import { createServer } from "node:http";
import { adminReport } from "./mock-admin.mjs";

let sex = "m";
let state = "full";
let garminLinked = true;
let admin = false;
let loggedIn = true;
const DAY = 86_400_000;
const pad = (n) => String(n).padStart(2, "0");
const iso = (d) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
const back = (n) => { const d = new Date(); d.setHours(0, 0, 0, 0); d.setDate(d.getDate() - n); return d; };
const ago = (n) => iso(back(n));
/** The same "random" every time, so two looks at a screen compare. */
const rnd = (seed) => { const x = Math.sin(seed * 127.1 + 11.7) * 43758.5453; return x - Math.floor(x); };
const wave = (i, base, amp, k = 1) => Math.round((base + amp * (Math.sin(i / 3.1 + k) * 0.6 + (rnd(i * 7 + k) - 0.5) * 1.2)) * 10) / 10;
const series = (n, fn) => Array.from({ length: n }, (_, i) => [ago(n - 1 - i), fn(i)]);
const whole = (n, base, amp, k) => series(n, (i) => Math.round(wave(i, base, amp, k)));

const sunday = (offset = 0) => back(new Date().getDay() - offset * 7);
const weekDay = (i, offset = 0) => { const d = sunday(offset); d.setDate(d.getDate() + i); return d; };
const PLAN = [["ריצת טמפו 8 ק״מ", "running", 48], ["כוח פלג גוף עליון", "strength", 55], null, ["אינטרוולים 6×800", "running", 52], ["שחיית סיבולת", "swimming", 40], ["ריצה ארוכה 16 ק״מ", "running", 95], null];
const today = new Date().getDay();
const EMOJI = { running: "🏃", strength: "🏋️", swimming: "🏊" };
const week = () => PLAN.map((w, i) => ({
  date: iso(weekDay(i)),
  planned: w && i >= today ? [{ name: w[0], sport: w[1], on_watch: i === today }] : [],
  done: w && i < today ? [{ name: w[0], sport: w[1], minutes: w[2] }] : [],
}));

const ring = (key, label, value, word, base, amp, k) => {
  const trend = whole(14, base, amp, k);
  trend[13][1] = value;
  trend[4][1] = null;
  return { key, label, value, as_of: ago(key === "hrv" ? 1 : 0), fill: 0.7, state: word, band: null, trend };
};
const w = (m, f, n) => ({ m, f, n })[sex];

const getToday = () => state === "empty"
  ? {
      rings: ["Body Battery", "HRV", "שינה", "דופק מנוחה"].map((label, i) => ({ key: ["body_battery", "hrv", "sleep", "rhr"][i], label, value: null, as_of: null, fill: 0, state: "unknown", band: null, trend: [] })),
      readiness_score: null, coach_line: null, alert: null, workouts: [], today_done: [], next_workout: null,
      week: week().map((d) => ({ ...d, planned: [], done: [] })),
      activity_rings: { day: { steps: 0, step_goal: 7500 }, week: { steps: 0, step_goal: 52500, intensity_minutes: 0, intensity_goal: 150, workouts: 0, workouts_goal: 3 }, streak_weeks: 0 },
      load_balance: null, readiness: null, more: { fitness: null, fatigue: null, vo2_max: null, race: null },
    }
  : {
      rings: [
        ring("body_battery", "Body Battery", 82, "good", 74, 16, 1), ring("hrv", "HRV", 48, "low", 55, 9, 2),
        ring("sleep", "שינה", 78, "normal", 74, 14, 3), ring("rhr", "דופק מנוחה", 46, "good", 48, 4, 4),
      ],
      readiness_score: 28,
      coach_line: "ציון המוכנות נמוך (28) וה-HRV מתחת לרגיל, כדאי להחליף לאימון קל וקצר",
      more: { fitness: 52, fatigue: 66, vo2_max: 51.8, race: race ? { name: race.name, days_left: 66 } : null },
      alert: { rule: "hrv", text: "ה־HRV מתחת לטווח הרגיל", since: ago(3), metric: "avg_hrv" },
      workouts: PLAN[today] ? [{ id: 50 + today, name: PLAN[today][0], sport: PLAN[today][1], on_watch: true, blocks: [{ kind: "warmup", seconds: 600 }, ...Array.from({ length: 6 }, () => [{ kind: "interval", seconds: 200 }, { kind: "recovery", seconds: 120 }]).flat(), { kind: "cooldown", seconds: 480 }] }] : [],
      today_done: [], next_workout: { id: 55, name: "ריצה ארוכה 16 ק״מ", sport: "running", date: ago(-1), on_watch: true },
      week: week(),
      activity_rings: { day: { steps: 6840, step_goal: 9000 }, week: { steps: 41200, step_goal: 63000, intensity_minutes: 186, intensity_goal: 150, workouts: 3, workouts_goal: 5 }, streak_weeks: 6 },
      load_balance: { form: -14, fitness: 52, fatigue: 66, zone: "building", word: "בונה כושר", advice: "עומס פרודוקטיבי" },
      readiness: {
        level: "easy", source: "garmin", title: "עדיף יום קל", advice: "אימון קל או קצר יותר מהמתוכנן", reasons: ["ציון המוכנות של Garmin נמוך (28 מתוך 100)", "ה־HRV בשבוע האחרון נמוך מהרגיל"],
        rows: [
          { key: "hrv", label: "HRV", value: "48 ממוצע שבועי", note: "נמוך ב־12% מהרגיל שלך (55)", bad: true },
          { key: "sleep", label: "שינה", value: "חוב של 3:20 שעות", note: "ב־7 הלילות האחרונים, מול יעד של 8:00", bad: false },
          { key: "load", label: "עומס", value: "Form ‎-14", note: "בונה כושר", bad: false },
        ],
        estimated: true,
      },
    };

const span = (q) => {
  const n = { week: 7, month: 30, year: 365 }[q.get("kind")] ?? 30;
  return n;
};
const getHealth = (q) => {
  const n = span(q);
  const year = n === 365;
  const m = (base, amp, k, band = null, alerts = [], total = false) => {
    const days = whole(n, base, amp, k);
    return { days, last_week: total ? base * 7 : base, last_week_is_total: total, band, alerts };
  };
  const none = state === "empty";
  return {
    start: ago(n - 1), end: ago(0), days_recorded: none ? 0 : 412, since: none ? null : ago(412),
    metrics: none ? {} : {
      avg_hrv: m(54, 9, 2, { mean: 55, low: 49, high: 62 }, [{ start: ago(3), end: ago(0) }]), respiration: m(14, 1.4, 5), resting_heart_rate: m(47, 4, 4, { mean: 47, low: 44, high: 50 }),
      body_battery_high: m(78, 16, 1), avg_stress_level: m(31, 12, 6), intensity_minutes: m(27, 26, 7, null, [], true), spo2: m(96, 2, 8),
    },
    sleep: none ? [] : series(n, (i) => i).filter((_, i) => !year || i % 7 === 0).map(([date, i]) => ({
      date, deep: 60 + Math.round(rnd(i) * 45), light: 200 + Math.round(rnd(i + 50) * 80), rem: 60 + Math.round(rnd(i + 90) * 50), awake: 8 + Math.round(rnd(i + 130) * 30),
      score: 58 + Math.round(rnd(i + 7) * 36), bed: "23:24", wake: "06:48",
    })),
    sleep_last_week_hours: none ? null : 6.9, sleep_alerts: [],
    vo2max: none ? [] : series(40, (i) => i).map(([, i]) => [ago((39 - i) * 9), +(48 + i * 0.09 + rnd(i) * 0.6).toFixed(1)]),
  };
};
const getDay = (q) => {
  const off = Number(q.get("offset") ?? 0);
  const start = back(off).getTime();
  const now = off ? start + DAY : Date.now();
  const steps = Math.floor((now - start) / 300_000);
  const hour = (i) => i / 12;
  const line = (fn) => Array.from({ length: steps }, (_, i) => [start + i * 300_000, Math.round(fn(hour(i), i))]).filter((_, i) => i < 150 || i > 156);
  const active = (h) => Math.exp(-((h - 7.4 - off * 0.3) ** 2) / 0.18);
  const bed = start - 36 * 60_000;
  let t = bed;
  const timeline = [];
  ["light", "deep", "light", "rem", "light", "deep", "light", "awake", "light", "rem", "light", "deep", "light", "rem", "awake", "light", "rem"].forEach((s, i) => {
    const len = ({ deep: 26, light: 22, rem: 20, awake: 4 }[s] + Math.round(rnd(i + off * 20) * 11)) * 60_000;
    timeline.push([t, t + len, s]);
    t += len;
  });
  const sum = (s) => Math.round(timeline.filter((x) => x[2] === s).reduce((a, x) => a + x[1] - x[0], 0) / 60_000);
  const at = (ms) => { const d = new Date(ms); return `${pad(d.getHours())}:${pad(d.getMinutes())}`; };
  const stages = { deep: sum("deep"), light: sum("light"), rem: sum("rem"), awake: sum("awake") };
  if (state === "empty") return { day: { start, end: start + DAY, now, empty: true, last_reading_at: null, sleep: null, hr: [], stress: [], battery: [], steps: [], summary: {} } };
  return { day: {
    start, end: start + DAY, now, empty: false, last_reading_at: now - 25 * 60_000,
    sleep: { minutes: stages.deep + stages.light + stages.rem, ...stages, score: 78 - off * 3, qualifier: "GOOD", bed: at(bed), wake: at(t), hrv: 48 + off, respiration: 14, timeline },
    hr: line((h, i) => 54 + (h > 6.5 ? 16 : 0) + active(h) * 78 + (rnd(i + off) - 0.5) * 12),
    stress: line((h, i) => (h < 6.5 ? 14 : 38) + rnd(i * 3 + off) * 28), battery: line((h) => (h < 7 ? 35 + h * 7 : 84 - (h - 7) * 3.6)),
    steps: Array.from({ length: Math.floor((now - start) / 900_000) }, (_, i) => [start + i * 900_000, i < 27 ? 0 : Math.round(rnd(i + off) ** 2 * 420 + active(i / 4) * 1700)]),
    summary: { steps: 6840, step_goal: 9000, distance_m: 5400, calories: 2140, active_calories: 560, floors: 7, intensity_minutes: 38, avg_hr: 68, resting_hr: 46, min_hr: 44, max_hr: 152, avg_stress: 33, battery_now: Math.round(84 - Math.max(0, (now - start) / 3_600_000 - 7) * 3.6), battery_high: 84, battery_low: 35, battery_charged: 49, battery_drained: 23 },
  } };
};

const EX = [["לחיצת חזה במוט", "חזה", 4, 34, 60], ["לחיצת כתפיים", "כתפיים", 3, 30, 35], ["חתירה בכבל", "גב", 4, 44, 50], ["פשיטת מרפקים", "יד אחורית", 3, 36, 20], ["כפיפת מרפקים", "יד קדמית", 3, 32, 14], ["סקוואט", "רגליים", 4, 32, 80], ["פלאנק", "ליבה", 2, 0, null]];
const muscles = (k = 1) => ({
  sets: EX.reduce((a, e) => a + e[2] * k, 0), unknown_sets: 2 * k,
  muscles: EX.map((e) => ({ muscle: e[1], sets: e[2] * k, reps: e[3] * k })).sort((a, b) => b.sets - a.sets),
  exercises: EX.map((e) => ({ exercise: e[0], muscle: e[1], sets: e[2] * k, reps: e[3] * k })),
});
const ACTS = [
  ["כוח פלג גוף עליון", "strength", "strength_training", 3360, 0, 118], ["ריצת טמפו", "running", "running", 2890, 8020, 158], ["שחיית סיבולת", "swimming", "lap_swimming", 2400, 1800, 132],
  ["רכיבה לירושלים עם הקבוצה של יום שישי בבוקר", "cycling", "road_biking", 9800, 71200, 141], ["ריצה קלה", "running", "running", 2100, 5600, 136], ["כוח רגליים", "strength", "strength_training", 3000, 0, 121],
  ["ריצה ידנית", "running", "running", 1800, 5000, null], ["הליכה", "walking", "walking", 3600, 5200, 98], ["אינטרוולים", "running", "running", 3100, 9100, 165], ["ריצה ארוכה", "running", "trail_running", 6100, 16300, 149],
].map(([name, sport, type, seconds, meters, avg_hr], i) => ({ id: i + 1, name, sport, type, start: `${ago(i * 2 + 1)}T0${6 + (i % 3)}:20:00`, seconds, meters, avg_hr, manual: i === 6 }));
const getActivity = (id) => {
  const a = ACTS[id - 1];
  if (!a) return null;
  const gym = a.type === "strength_training";
  const n = 240;
  const arr = (fn) => Array.from({ length: n }, (_, i) => fn(i));
  const run = !gym && a.sport !== "swimming" && !a.manual;
  const nul = arr(() => null);
  const speed = a.meters / a.seconds;
  return {
    ...a, max_hr: a.avg_hr && a.avg_hr + 24, calories: 480 + id * 20, status: a.manual ? "manual" : "ready",
    extra: { avg_speed: speed, max_speed: speed * 1.4, elevation_gain: run ? 134 : 0, elevation_loss: 128, ...(a.sport === "cycling" ? { bike_cadence: 84, avg_power: 190, norm_power: 205 } : run ? { cadence: 172 } : {}), aerobic_te: 3.4, anaerobic_te: 1.2, load: 142, te_label: "TEMPO", ...(gym ? { sets: 25 } : {}) },
    sets: gym ? EX.flatMap((e) => Array.from({ length: e[2] }, () => ({ exercise: e[0], muscle: e[1], reps: e[3] ? Math.round(e[3] / e[2]) : null, kg: e[4], seconds: 45 }))) : [],
    muscles: gym ? muscles() : null,
    detail: a.manual ? null : {
      version: 2,
      points: {
        t: arr((i) => (i * a.seconds) / n), d: a.meters ? arr((i) => (i * a.meters) / n) : arr(() => 0), hr: arr((i) => Math.round(a.avg_hr + 14 * Math.sin(i / 14) + rnd(i) * 6 - (i < 15 ? 25 - i : 0))),
        speed: run ? arr((i) => +(speed * (1 + 0.12 * Math.sin(i / 11) + (rnd(i + 9) - 0.5) * 0.08)).toFixed(2)) : nul, elev: run ? arr((i) => 60 + 34 * Math.sin(i / 38) + 12 * Math.sin(i / 9)) : nul,
        cad: run ? arr((i) => (a.sport === "cycling" ? 84 : 172) + Math.round(6 * Math.sin(i / 8))) : nul, power: a.sport === "cycling" ? arr((i) => 190 + Math.round(60 * Math.sin(i / 7) * rnd(i))) : nul,
        lat: run ? arr((i) => 32.08 + 0.012 * Math.sin((i / n) * 6.28)) : nul, lon: run ? arr((i) => 34.79 + 0.016 * Math.cos((i / n) * 6.28)) : nul,
      },
      track: run ? arr((i) => [32.08 + 0.012 * Math.sin((i / n) * 6.28), 34.79 + 0.016 * Math.cos((i / n) * 6.28)]) : [],
      splits: run ? Array.from({ length: Math.ceil(a.meters / 1000) }, (_, i) => ({ index: i + 1, meters: Math.min(1000, a.meters - i * 1000), seconds: 350, pace: Math.round(1000 / speed + (rnd(i) - 0.5) * 40), avg_hr: 140 + i, gain: 8 })) : [],
      split_meters: 1000, laps: [],
      lengths: a.sport === "swimming" ? Array.from({ length: 36 }, (_, i) => ({ index: i + 1, seconds: 62 + Math.round(rnd(i) * 14), meters: 50, stroke: i % 9 === 8 ? "backstroke" : i % 7 === 6 ? "breaststroke" : "freestyle", strokes: 38, swolf: 98 + Math.round(rnd(i + 4) * 14) })) : [],
      zones: [1, 2, 3, 4, 5].map((zone, i) => ({ zone, seconds: [240, 900, 1100, 480, 90][i], low: [98, 117, 137, 156, 176][i] })), drift: run ? 4.2 : null,
    },
  };
};
const SPORT_KEYS = ["running", "strength", "swimming", "cycling"];
const getWorkouts = (q) => {
  const kind = q.get("kind");
  const n = kind === "week" ? 7 : kind === "year" ? 52 : 30;
  const none = state === "empty";
  const hours_by_sport = Array.from({ length: n }, (_, i) => {
    const row = { start: ago((n - 1 - i) * (kind === "year" ? 7 : 1)) };
    SPORT_KEYS.forEach((s, k) => { row[s] = rnd(i * 5 + k) > (kind === "year" ? 0.25 : 0.68) ? +(rnd(i + k * 31) * (kind === "year" ? 3 : 1.5)).toFixed(1) : 0; });
    return row;
  });
  const t = none ? { workouts: 0, distance_km: 0, hours: 0, elevation_m: 0 } : kind === "year" ? { workouts: 214, distance_km: 2310, hours: 236.4, elevation_m: 24300 } : kind === "week" ? { workouts: 4, distance_km: 42.3, hours: 5.6, elevation_m: 310 } : { workouts: 18, distance_km: 164.2, hours: 21.4, elevation_m: 1820 };
  return { totals: t, previous: { workouts: 15, distance_km: 151, hours: 22.8, elevation_m: 1700 }, bucket: kind === "year" ? "week" : "day", hours_by_sport: none ? [] : hours_by_sport };
};
const getLoad = (q) => {
  if (state === "empty") return { days: [] };
  const n = Math.max(42, span(q));
  let fit = 40, fat = 45;
  return { days: Array.from({ length: n }, (_, i) => {
    const load = rnd(i * 3) > 0.45 ? Math.round(40 + rnd(i) * 130) : 0;
    fit += (load - fit) / 42; fat += (load - fat) / 7;
    return { date: ago(n - 1 - i), load, fitness: +fit.toFixed(1), fatigue: +fat.toFixed(1), form: +(fit - fat).toFixed(1) };
  }) };
};
const doneAt = (d, i, p) => ({ id: i + 1, label: p[0], name: p[0], sport: p[1], start: `${iso(d)}T07:20:00`, seconds: p[2] * 60, minutes: p[2], km: p[1] === "running" ? 8 : null, manual: i === 1 });
const getSchedule = (q) => {
  const offset = Number(q.get("offset") ?? 0);
  const names = ["ראשון", "שני", "שלישי", "רביעי", "חמישי", "שישי", "שבת"];
  return {
    offset, can_prev: offset > -8, can_next: offset < 8,
    days: PLAN.map((p, i) => {
      const d = weekDay(i, offset);
      const past = iso(d) < ago(0);
      return {
        date: iso(d), name: names[i], short: `${d.getDate()}.${d.getMonth() + 1}`, is_today: iso(d) === ago(0), is_past: past,
        done: p && past && state !== "empty" ? [doneAt(d, i, p), ...(i === 0 ? [doneAt(d, 2, ["שחיית סיבולת", "swimming", 40])] : [])] : [],
        planned: p && !past && state !== "empty" ? [{ id: 50 + i, name: p[0], sport: p[1], activity: null, emoji: EMOJI[p[1]], state: "planned", on_watch: i === today, can_send: i !== today, files: ["fit"] }] : [],
        template: [],
      };
    }),
    pick_days: Array.from({ length: 7 }, (_, i) => ({ date: ago(-i), label: names[back(-i).getDay()] })),
  };
};

let race = { name: "מרתון תל אביב", date: ago(-66), distance_m: 42195, target_seconds: 12600 };
const raceView = () => {
  if (!race || state === "empty") return null;
  const predicted = { 5000: 1330, 10000: 2790, 21097: 6240, 42195: 13260 }[race.distance_m] ?? null;
  return { ...race, days_left: Math.round((new Date(`${race.date}T00:00:00`) - back(0)) / DAY), predicted_seconds: predicted, gap_seconds: predicted && race.target_seconds ? predicted - race.target_seconds : null };
};
const getGoals = () => {
  const none = state === "empty";
  const trend = (start, drop) => series(52, (i) => i).map(([, i]) => [ago((51 - i) * 7), Math.round(start - (drop * i) / 51 + (rnd(i) - 0.5) * start * 0.01)]);
  const race4 = [["5k", "5 ק״מ", 1420, 90], ["10k", "10 ק״מ", 2980, 190], ["half", "חצי מרתון", 6700, 460], ["marathon", "מרתון", 14300, 1040]];
  return {
    goal_race: raceView(), week: none ? week().map((d) => ({ ...d, planned: [], done: [] })) : week(),
    races: none ? [] : race4.map(([key, label, s, drop]) => ({ key, label, days: trend(s, drop), now: s - drop, before: s - drop / 2 })),
    plans: none ? [] : [{ discipline: "running", updated: ago(9) }, { discipline: "strength", updated: ago(21) }],
  };
};
const getRecords = () => state === "empty"
  ? { personal_records: [], reached: [], next: [], streak_weeks: 0, streak_rule: 3, year: { workouts: 0, km: 0, hours: 0, top_sport: null, hours_by_sport: {}, best_month: null, best_month_hours: 0, longest: null, farthest: null } }
  : {
      personal_records: [["5k", "running", "5 ק״מ", "21:58"], ["10k", "running", "10 ק״מ", "46:12"], ["half", "running", "חצי מרתון", "1:43:20"], ["ride", "cycling", "הרכיבה הארוכה", "112.4 ק״מ"], ["swim", "swimming", "1,000 מ׳ בחתירה", "18:40"]].map(([key, sport, label, value], i) => ({ key, sport, label, value, date: i === 3 ? null : ago(40 + i * 60) })),
      reached: [["🎯", "200 אימונים"], ["📏", "2,000 ק״מ"], ["🎯", "150 אימונים"], ["📏", "1,000 ק״מ"], ["🎯", "100 אימונים"]].map(([icon, text], i) => ({ icon, text, date: ago(20 + i * 70) })),
      next: [{ icon: "🎯", text: "250 אימונים", progress: 214, target: 250 }, { icon: "📏", text: "3,000 ק״מ", progress: 2310, target: 3000 }],
      streak_weeks: 6, streak_rule: 3,
      year: { workouts: 214, km: 2310, hours: 236, top_sport: "running", hours_by_sport: { running: 118, cycling: 52, strength: 41, swimming: 19, walking: 6 }, best_month: ago(60).slice(0, 7), best_month_hours: 27, longest: { name: "רכיבה", minutes: 286, date: ago(120) }, farthest: { name: "רכיבה", km: 112.4, date: ago(120) } },
    };

const utc = (min) => new Date(Date.now() - min * 60_000).toISOString().replace("Z", "");
let messages = [
  { id: 1, role: "user", content: "איך נראה השבוע שלי?", channel: "telegram", created_at: utc(1500) },
  { id: 2, role: "assistant", content: "*שבוע טוב עד עכשיו.* שלושה אימונים מתוך חמישה, והעומס עולה בקצב סביר.\nה־HRV ירד קצת, ולכן כדאי לשמור על יום קל לפני האינטרוולים.", channel: "telegram", created_at: utc(1498) },
  { id: 3, role: "assistant", content: "סיכום הבוקר: ציון שינה 78, מוכנות 64.", channel: "system", created_at: utc(300) },
  { id: 4, role: "user", content: "תבנה לי אימון אינטרוולים למחר", channel: "web", created_at: utc(12) },
  { id: 5, role: "assistant", content: "הנה הצעה ל־52 דקות. אפשר לשלוח אותה לשעון.", channel: "web", created_at: utc(10) },
];
const wcard = (id, name, day) => ({ id, name, sport: "running", emoji: "🏃", minutes: 52, day, text: "*חימום* 10 דקות קל\n*עיקר* 6×800 מ׳ בקצב 4:20, מנוחה 2 דקות\n*שחרור* 8 דקות קל", can_send: true, files: ["fit"] });
const days = () => Array.from({ length: 7 }, (_, i) => ({ date: ago(-i), label: back(-i).toLocaleDateString("he-IL", { weekday: "long", day: "numeric", month: "numeric" }) }));
let cards = [{ key: "w1", created_at: utc(11), kind: "workout", days: days(), ...wcard(71, "אינטרוולים 6×800", ago(-1)) }];

let avatar = { photo: null, initials: null };
const eaten = [{ id: 1, calories: 420, at: "08:10" }, { id: 2, calories: 680, at: "13:05" }];
const manual = [{ id: 7, label: "ריצה", day: "אתמול", minutes: 30, distance_m: 5000 }];
/** One proposal (71, a draft), and the week's workouts (50-56). An edit stays until the mock restarts. */
const specs = {};
const runSpec = (name) => ({ sport: "running", name, steps: [
  { kind: "warmup", end: "time", seconds: 600, target: { type: "heart_rate_zone", zone: 2 } },
  { kind: "repeat", times: 6, steps: [{ kind: "interval", end: "distance", meters: 800, target: { type: "pace", low: 255, high: 265 } }, { kind: "recovery", end: "time", seconds: 120, target: { type: "none" } }] },
  { kind: "cooldown", end: "time", seconds: 480, target: { type: "none" } },
] });
const gymSpec = (name) => ({ sport: "strength", name, steps: [
  { kind: "warmup", end: "time", seconds: 300, target: { type: "none" } },
  { kind: "exercise", exercise: "Barbell Bench Press", sets: 4, reps: 8, weight_kg: 60, rest_seconds: 90 },
  { kind: "exercise", exercise: "Plank", sets: 3, seconds: 45, rest_seconds: 60 },
] });
function workoutDetail(id) {
  const plan = PLAN[id - 50];
  const gym = plan?.[1] === "strength";
  const spec = specs[id] ??= gym ? gymSpec(plan[0]) : runSpec(plan?.[0] ?? "אינטרוולים 6×800");
  return {
    id, name: spec.name, sport: spec.sport, status: id === 71 ? "draft" : id - 50 === today ? "sent" : "planned", day: id === 71 ? ago(-1) : iso(weekDay(id - 50)), minutes: 52,
    text: gym ? "*חימום* 5 דקות\n*Barbell Bench Press* 4×8, 60 ק״ג\n*Plank* 3×45 שניות" : "*חימום* 10 דקות, אזור דופק 2\n*6 חזרות:* 800 מ׳ בקצב 4:15 עד 4:25, מנוחה 2 דקות\n*שחרור* 8 דקות",
    spec, targets: gym ? ["none"] : ["cadence", "heart_rate", "heart_rate_zone", "none", "pace"], ends: gym ? ["lap_button", "time"] : ["distance", "lap_button", "time"],
    pick_days: Array.from({ length: 14 }, (_, i) => ({ date: ago(-i), label: back(-i).toLocaleDateString("he-IL", { weekday: "long", day: "numeric", month: "numeric" }) })), can_send: true, files: ["fit"],
  };
}
const settings = { daily_summary_hour: 7, weekly_summary_day: 6, weekly_summary_hour: 20, notify_post_workout: true, notify_anomalies: true, sleep_target_minutes: 480, gender_choice: null, telegram_linked: true, email: "demo@example.com", garmin: { linked: true, paused: false, last_sync_at: new Date(Date.now() - 1_500_000).toISOString() } };
const genderOf = () => { const garmin = { m: "male", f: "female", n: null }[sex]; const c = settings.gender_choice; return c === "none" ? null : c ?? garmin; };
const notes = [["post_workout", "*ריצת טמפו* 8 ק״מ ב־48 דקות. הקצב היה יציב.", { type: "activity", id: 2 }], ["anomaly", "ה־HRV מתחת לטווח הרגיל כבר שלושה ימים.", { type: "coach" }], ["weekly_report", "סיכום השבוע מוכן: ארבעה אימונים, 5.6 שעות.", { type: "coach" }], ["record", "שיא אישי חדש ב־5 ק״מ: 21:58.", { type: "tab", tab: "records" }]].map(([kind, text, link], i) => ({ id: 9 - i, kind, text, link, created_at: new Date(Date.now() - (i * 20 + 2) * 3_600_000).toISOString(), read: i > 1 }));

function get(p, q) {
  switch (p) {
    case "/api/today": return getToday();
    case "/api/web/me": return { user_id: 1, display_name: "דנה־לי בן־שושן", email: "demo@example.com", garmin_linked: garminLinked, is_admin: admin, gender: genderOf() };
    case "/api/calories": return state === "empty" ? { tracking: false, reminders: [] } : { tracking: true, target: 2300, consumed: eaten.reduce((a, e) => a + e.calories, 0), entries: eaten, burned: 2140, burn_source: "garmin", burn_provisional: true, weekly_average: 2210, reminders: [13, 20] };
    case "/api/health-metrics": return getHealth(q);
    case "/api/health-day": return getDay(q);
    case "/api/health-day/latest": return { day: state === "empty" ? null : { ...getDay(new URLSearchParams("offset=1")).day, offset: 1 } };
    case "/api/avatar": return avatar;
    case "/api/exercises": return { names: ["Barbell Back Squat", "Barbell Bench Press", "Barbell Deadlift", "Pull-up", "Plank"].filter((n) => n.toLowerCase().includes((q.get("q") ?? "").toLowerCase())) };
    case "/api/workouts": return getWorkouts(q);
    case "/api/load": return getLoad(q);
    case "/api/calendar": return { start: ago(364), end: ago(0), days: state === "empty" ? [] : Array.from({ length: 365 }, (_, i) => ({ date: ago(364 - i), load: rnd(i * 3) > 0.42 ? Math.round(30 + rnd(i) * 190) : 0 })).filter((d) => d.load) };
    case "/api/activities/month": {
      const m = q.get("month");
      return { activities: state === "empty" ? [] : ACTS.filter((a) => a.start.startsWith(m)).reverse(), since: state === "empty" ? null : ago(90).slice(0, 7) };
    }
    case "/api/activities": return { activities: state === "empty" ? [] : ACTS, more: false };
    case "/api/muscles": return { days: Number(q.get("days") ?? 30), workouts: 7, workouts_with_sets: 6, ...muscles(4) };
    case "/api/schedule": return getSchedule(q);
    case "/api/goals": return getGoals();
    case "/api/records": return getRecords();
    case "/api/manual": return { types: [["running", "ריצה", true, false], ["strength", "כוח", false, false], ["swimming", "שחייה", true, true], ["cycling", "רכיבה", true, false], ["yoga", "יוגה", false, false]].map(([key, label, distance, swim]) => ({ key, label, distance, swim })), days: [{ offset: 0, label: "היום" }, { offset: 1, label: "אתמול" }, { offset: 2, label: "שלשום" }], efforts: [{ value: 3, label: "קל" }, { value: 5, label: "בינוני" }, { value: 8, label: "קשה" }], default_effort: 5, recent: manual };
    case "/api/sync-status": return syncStatus();
    case "/api/history-status": return state === "empty" ? { status: "running", percent: 63 } : { status: "done", percent: 100 };
    case "/api/notifications/unread": return { unread: notes.filter((n) => !n.read).length };
    case "/api/notifications": return { items: state === "empty" ? [] : notes.map((n) => ({ ...n })), unread: notes.filter((n) => !n.read).length, more: false };
    case "/api/settings": return { ...settings, gender_garmin: { m: "male", f: "female", n: null }[sex] };
    case "/api/settings/usage": return { job: "usage" };
    case "/api/chat/job/usage": return { state: "done", result: { ok: true, usage: { blocked: false, limit: 4_000_000, used: 1_460_000, left: 2_540_000, renews: "2027-01-01" } } };
    case "/api/settings/profile": return { profile: { "ימי אימון": "ראשון, רביעי, שישי", "מטרה": "מרתון מתחת ל־3:30" }, notes: [{ id: 1, text: "מעדיפים לרוץ בבוקר" }] };
    case "/api/chat/history": return q.get("after") ? { messages: messages.filter((m) => m.id > Number(q.get("after"))), more: false } : { messages: state === "empty" ? [] : messages, more: false };
    case "/api/chat/cards": return { cards: state === "empty" ? [] : cards };
    case "/api/chat/builder": return { sports: [{ key: "running", emoji: "🏃", label: "ריצה", focus: [{ key: "easy", label: "קל" }, { key: "tempo", label: "טמפו" }], distance: { min: 1000, max: 42000 } }, { key: "strength", emoji: "🏋️", label: "כוח", focus: [{ key: "full", label: "כל הגוף" }], distance: null }, { key: "swimming", emoji: "🏊", label: "שחייה", focus: [{ key: "endurance", label: "סיבולת" }], distance: { min: 400, max: 6000 } }], durations: [30, 45, 60, 90], minutes: { min: 10, max: 240 }, days: days() };
    case "/api/push/key": return { public_key: null };
    case "/api/widget/key": return widgetKey;
    case "/api/web/auth/passkeys": return { passkeys: [] };
    case "/api/web/auth/sender": return { email: "noreply@example.com" };
    default: {
      const planned = p.match(/^\/api\/workouts\/(\d+)$/);
      if (planned) return workoutDetail(Number(planned[1]));
      const act = p.match(/^\/api\/activities\/(\d+)$/);
      if (act) return getActivity(Number(act[1]));
      if (admin && p.startsWith("/api/admin/")) return adminReport(p, q);
      if (p === "/api/chat/job/coach") return coachWrites();
      if (p.startsWith("/api/chat/job/")) return { state: "done", result: { ok: true, message: "נשמר" } };
      return null;
    }
  }
}

function planner({ action, ...a }) {
  if (action === "cal_add") eaten.push({ id: Date.now(), calories: a.calories, at: new Date().toTimeString().slice(0, 5) });
  if (action === "manual_add") manual.unshift({ id: Date.now(), label: a.type, day: "היום", minutes: a.minutes, distance_m: a.distance_m ?? null });
  if (action === "race_save") race = { name: a.name, date: a.date, distance_m: a.distance_m, target_seconds: a.target_seconds ?? null };
  if (action === "race_delete") race = null;
  if (action === "workout_edit") specs[a.workout_id] = a.spec;
}

let widgetKey = { active: false, last_used_at: null };

/** A sync takes six seconds; /api/__mock?watch=new|same|fail picks what it brings. */
let syncEnds = 0;
let watchMode = "new";
let lastSync = new Date(Date.now() - 1_500_000).toISOString();
let watchSync = new Date(Date.now() - 14_400_000).toISOString();
function syncStatus() {
  const syncing = Date.now() < syncEnds;
  if (!syncing && syncEnds) {
    if (watchMode !== "fail") lastSync = new Date().toISOString();
    if (watchMode === "new") watchSync = new Date(Date.now() - 60_000).toISOString();
    syncEnds = 0;
  }
  return { last_synced_at: lastSync, watch_synced_at: watchSync, syncing, linked: true };
}

// The coach's sample answer: two seconds of thought, then written over about four.
const ANSWER = "קיבלתי. זו תשובה לדוגמה משרת הדמה.\n\n*השבוע שלך:*\n• שלוש ריצות, סך הכול 24 ק״מ\n• שינה ממוצעת של 7:20 שעות\n• דופק מנוחה יציב\n\nמחר כדאי לצאת לריצה קלה של 40 דקות, בקצב שמאפשר לדבר. אם הרגליים כבדות, אפשר להחליף בהליכה.";
let asked = null;
function coachWrites() {
  if (!asked) return { state: "done", result: { ok: true } };
  const written = Math.max(0, Date.now() - asked.at - 2000) / 4000;
  if (written < 1) return { state: "pending", text: ANSWER.slice(0, Math.floor(ANSWER.length * written)) };
  messages = [...messages, { id: messages.length + 1, role: "user", content: asked.text, channel: "web", created_at: utc(0) }, { id: messages.length + 2, role: "assistant", content: ANSWER, channel: "web", created_at: utc(0) }];
  asked = null;
  return { state: "done", result: { ok: true } };
}

createServer((req, res) => {
  const url = new URL(req.url, "http://localhost");
  const out = (body, code = 200) => { res.writeHead(code, { "Content-Type": "application/json; charset=utf-8" }); res.end(JSON.stringify(body)); };
  if (url.pathname === "/api/__mock") {
    sex = url.searchParams.get("sex") ?? sex;
    state = url.searchParams.get("state") ?? state;
    garminLinked = url.searchParams.get("garmin") !== "0";
    admin = url.searchParams.get("admin") === "1";
    watchMode = url.searchParams.get("watch") ?? watchMode;
    loggedIn = url.searchParams.get("login") !== "0";
    return out({ sex, state });
  }
  if (!loggedIn) return out({ detail: "not logged in" }, 401);
  if (req.method === "GET") {
    if (state === "error" && !/web\/me|unread|history-status/.test(url.pathname)) return out({ detail: "mock error" }, 500);
    const body = get(url.pathname, url.searchParams);
    return body ? out(body) : out({}, 404);
  }
  let raw = "";
  req.on("data", (c) => (raw += c));
  req.on("end", () => {
    const body = raw ? JSON.parse(raw) : {};
    if (url.pathname === "/api/auth") return out({ token: "mock", first_name: "דנה", garmin_linked: true, gender: genderOf() });
    // The real server refuses a change without this header.
    if (req.headers["x-requested-with"] !== "garmin-ai") return out({ detail: "missing request header" }, 403);
    if (req.method === "PUT" && url.pathname === "/api/avatar") {
      if ("photo" in body) avatar.photo = body.photo ? `data:image/jpeg;base64,${body.photo}` : null;
      if ("initials" in body) avatar.initials = body.initials;
      return out(avatar);
    }
    if (req.method === "PUT" && url.pathname === "/api/settings") { Object.assign(settings, body); return out(get("/api/settings", url.searchParams)); }
    if (url.pathname === "/api/planner/action") planner(body);
    if (url.pathname === "/api/chat/send") { asked = { text: body.text, at: Date.now() }; return out({ job: "coach" }); }
    if (url.pathname === "/api/chat/card") cards = [];
    if (url.pathname === "/api/notifications/read") { notes.forEach((n) => (n.read = true)); return out({ unread: 0 }); }
    if (url.pathname === "/api/widget/key") { widgetKey = { active: true, last_used_at: null }; return out({ key: "mock-key" }); }
    if (url.pathname === "/api/widget/key/revoke") { widgetKey = { active: false, last_used_at: null }; return out(widgetKey); }
    if (url.pathname === "/api/sync") { syncEnds = Date.now() + 6000; return out({ status: "started" }); }
    return out({ job: "1", status: "ok" });
  });
}).listen(8001, "127.0.0.1", () => console.log("mock API with invented data on http://127.0.0.1:8001"));
