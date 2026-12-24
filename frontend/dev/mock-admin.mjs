/**
 * Invented numbers for the owner's dashboard, in the shapes that
 * backend/app/services/admin_reports.py returns. No real member is in here.
 */

const DAY = 86_400_000;
const pad = (n) => String(n).padStart(2, "0");
const dayIso = (n) => { const d = new Date(Date.now() - n * DAY); return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`; };
const at = (hours) => new Date(Date.now() - hours * 3_600_000).toISOString();
const rnd = (seed) => { const x = Math.sin(seed * 91.7 + 4.3) * 43758.5453; return x - Math.floor(x); };
const between = (seed, low, high) => Math.round(low + rnd(seed) * (high - low));
const lastDays = (n, fn) => Array.from({ length: n }, (_, i) => ({ date: dayIso(n - 1 - i), ...fn(i) }));

const KINDS = ["anomaly", "chat", "daily_summary", "post_workout", "weekly_summary"];
const LIMIT = 40;
const person = (id, name, extra = {}) => ({
  id, name, username: null, email: null, telegram: true, web: false, active: true, admin: false, joined: at(24 * (20 + id * 9)),
  daily_limit: LIMIT, last_active: at(id * 5), requests: 640 - id * 80, channels_used: ["bot", "miniapp"], messages: 120 - id * 15,
  tokens: 2_400_000 - id * 310_000, cost: 9.4 - id * 1.2, calls: 210 - id * 25,
  garmin: { linked: true, last_sync: at(id), error: null }, blocked: false, custom_limit: false, ...extra,
});
const USERS = [
  person(1, "דנה־לי בן־שושן", { admin: true, web: true, email: "demo@example.com", channels_used: ["bot", "miniapp", "web"] }),
  person(2, "יואב", { username: "yoav_demo" }),
  person(3, "אלכסנדרה קונסטנטינופולסקי", { web: true, telegram: false, email: "a.very.long.address@example.com", channels_used: ["web"], daily_limit: 80, custom_limit: true }),
  person(4, "מאיה", { garmin: { linked: true, last_sync: at(52), error: "login expired" } }),
  person(5, "@runner_demo", { username: "runner_demo", garmin: null, daily_limit: 0, blocked: true, custom_limit: true }),
];

function incident(id, severity, key, label, text, opened, resolved = null, acknowledged = null) {
  return {
    id, source: key === "stale_sync" ? "app" : "server", key, severity, text, label,
    opened_at: at(opened), last_seen_at: at(resolved ?? 0.1), resolved_at: resolved === null ? null : at(resolved),
    acknowledged_at: acknowledged === null ? null : at(acknowledged), minutes: Math.round((opened - (resolved ?? 0)) * 60),
  };
}
const OPEN = [
  incident(1, "critical", "backup", "גיבוי", "הגיבוי האחרון בן 31 שעות.", 5),
  incident(2, "warning", "stale_sync", "סנכרון Garmin", "חשבון אחד לא הסתנכרן יותר מ־30 שעות.", 22),
];
const RESOLVED = [
  incident(3, "warning", "memory", "זיכרון", "הזיכרון עבר 80%.", 90, 88.5),
  incident(4, "critical", "site", "האתר", "האתר לא ענה בבדיקה.", 200, 199.6, 199.9),
];
const note = (id, user, status, category, label, text, extra = {}) => ({
  id, user_id: user.id, name: user.name, channel: "bot", category, label, text, context: "settings",
  created_at: at(id * 11), status, reply: null, replied_at: null, ...extra,
});
const FEEDBACK = [
  note(1, USERS[1], "new", "bug", "באג", "הגרף של השבוע לא נטען אצלי בבוקר."),
  note(2, USERS[2], "read", "idea", "רעיון", "אפשר להוסיף יעד לשחייה?", { channel: "web" }),
  note(3, USERS[3], "done", "other", "אחר", "תודה, עובד מצוין.", { reply: "תודה!", replied_at: at(20) }),
];
const EVENTS = [
  ["login", "כניסה לאתר"], ["login_failed", "כניסה שנכשלה"], ["password_reset", "איפוס סיסמה"], ["limit_changed", "שינוי מכסה"],
].flatMap(([event, label], i) => [0, 1].map((n) => ({
  id: i * 2 + n, at: at(i * 14 + n * 5), event, label, user_id: USERS[(i + n) % 4].id, name: USERS[(i + n) % 4].name,
  by: event === "limit_changed" ? USERS[0].name : null, ip: "203.0.113.7", detail: event === "limit_changed" ? { from: 40, to: 80 } : null,
})));

function serverPoints(days) {
  const step = days <= 7 ? 1 / 6 : 1;
  const count = Math.round((days * 24) / step);
  const points = [];
  for (let i = count; i >= 0; i--) {
    const hours = i * step;
    // Seven hours without a reading, to see that the line breaks there.
    if (hours > 60 && hours < 67) continue;
    const busy = 12 + 10 * Math.sin(hours / 3.8);
    points.push({
      t: at(hours), load_pct: +(busy + rnd(i) * 9).toFixed(1), mem: +(58 + 5 * Math.sin(hours / 30) + rnd(i + 5) * 2).toFixed(1),
      disk: +(41 - hours / 200).toFixed(1), services_down: i === Math.round(count / 3) ? 1 : 0, site_ok: i !== Math.round(count / 2),
      errors: rnd(i * 3) > 0.97 ? 2 : 0, backup_age_h: 9,
    });
  }
  return points;
}

const REPORTS = {
  overview: () => ({
    users: { total: 5, new_7d: 1, telegram: 4, web: 2, garmin: 4 }, active: { today: 3, d7: 4, d30: 5 }, messages_today: 17,
    tokens: { today: 214_000, month: 6_300_000 }, cost: { today: 0.84, month: 23.6, budget: 50 },
    days: lastDays(14, (i) => ({ active: between(i, 2, 5), messages: between(i + 20, 6, 28), tokens: between(i + 40, 90_000, 420_000), cost: 0.9 })),
    newest: USERS, issues: { open: 2, critical: 1 }, feedback: { new: 1 }, requests: 2,
  }),
  users: () => ({
    users: USERS, default_limit: LIMIT, max_users: 20,
    requests: {
      telegram: [{ chat_id: 900, name: "נועם", username: "noam_demo", requested_at: at(3) }],
      web: [{ id: 7, name: "רוני", email: "roni@example.com", requested_at: at(26) }],
    },
  }),
  ai: (days) => {
    const today = new Date().getDate();
    let running = 0;
    return {
      kinds: KINDS,
      daily: lastDays(days, (i) => ({ tokens: Object.fromEntries(KINDS.map((k, n) => [k, between(i * 5 + n, 5_000, k === "chat" ? 240_000 : 60_000)])), cost: +(0.4 + rnd(i)).toFixed(2), calls: 20 })),
      totals: { input: 900_000, output: 310_000, cache_read: 4_600_000, cache_write: 520_000, cost: 23.6, calls: 640, users: 5, cache_hit: 0.764 },
      by_model: [{ model: "example-model-large", tokens: 5_100_000, cost: 21.2, calls: 480 }, { model: "example-model-small", tokens: 1_230_000, cost: 2.4, calls: 160 }],
      by_kind: KINDS.map((kind, i) => ({ kind, tokens: 2_600_000 - i * 500_000, cost: 9 - i * 1.6, calls: 260 - i * 45 })),
      top_users: USERS.map(({ id, name, tokens, cost, calls }) => ({ id, name, tokens, cost, calls })),
      month: { budget: 50, per_member_limit: 10, days: lastDays(today, (i) => ({ cost: +(running += 0.5 + rnd(i)).toFixed(2) })) },
    };
  },
  activity: (days) => ({
    heatmap: Array.from({ length: 7 }, (_, d) => Array.from({ length: 24 }, (_, h) => [d, h, h < 6 ? 0 : between(d * 24 + h, 0, h > 17 ? 60 : 28)])).flat().filter((x) => x[2]),
    daily: lastDays(days, (i) => ({ dau: between(i, 1, 4), wau: between(i + 9, 4, 5), mau: 5, bot: between(i, 20, 60), miniapp: between(i + 3, 40, 160), web: between(i + 6, 10, 90), watch: between(i + 2, 0, 25) })),
    queues: { celery: 0, coach: 2 }, garmin: { linked: 4, stale: 1, errors: 1, throttled: false },
  }),
  server: (days) => ({
    now: { at: at(0.1), stale: false, load1: 0.42, cpu_count: 2, mem_used_pct: 61.2, disk_used_pct: 41, services_up: 7, services_total: 7, site_ok: true, error_lines: 0, backup_age_h: 9, commit: "abc1234" },
    points: serverPoints(days),
  }),
  issues: () => ({ open: OPEN, resolved: RESOLVED, counts: { resolved: 2, median_minutes: 90 } }),
  feedback: () => ({ items: FEEDBACK, counts: { new: 1, read: 1, done: 1 } }),
  audit: () => ({ events: EVENTS, kinds: [...new Map(EVENTS.map((e) => [e.event, { event: e.event, label: e.label }])).values()] }),
};

/** The body for an /api/admin GET, or null when there is no such report. */
export function adminReport(path, query) {
  const days = Number(query.get("days") ?? 30);
  if (path === "/api/admin/report") {
    const build = REPORTS[query.get("section")];
    return build ? { report: { days, ...build(days) } } : null;
  }
  const id = Number(path.match(/^\/api\/admin\/member\/(\d+)$/)?.[1]);
  if (!id) return null;
  const user = USERS.find((u) => u.id === id);
  if (!user) return { report: { found: false } };
  return {
    report: {
      found: true, user, default_limit: LIMIT, garmin: user.garmin && { ...user.garmin, linked_at: user.joined }, feedback_sent: 1,
      per_day: lastDays(days, (i) => ({ requests: between(i, 0, 40), messages: between(i + 2, 0, 9), tokens: between(i + 4, 0, 120_000), cost: 0.2 })),
      by_kind: KINDS.slice(0, 3).map((kind, i) => ({ kind, tokens: 500_000 - i * 120_000, cost: 2 - i * 0.5, calls: 60 - i * 12 })),
      events: EVENTS.filter((e) => e.user_id === id),
    },
  };
}
