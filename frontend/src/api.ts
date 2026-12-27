/**
 * Talking to our API (the webapp service behind Caddy, /api/*).
 *
 * Inside Telegram:
 * 1. authenticate() sends Telegram's signed initData to /api/auth and gets
 *    back a JWT that is valid for an hour.
 * 2. apiGet() / apiPost() send that token with every request. If it has expired
 *    (401), it asks for a new one once and repeats the request.
 * The token lives only in memory, never in localStorage: closing the Mini
 * App throws it away, and a new launch brings fresh initData anyway.
 *
 * In a browser (the website):
 * The login sets two HttpOnly cookies that this code never sees - the
 * browser sends them by itself. A 401 means the 15-minute one ran out:
 * one call to /api/web/auth/refresh renews both, then the request is
 * repeated.
 *
 * In both, every request carries the X-Requested-With header: the API
 * demands it of anything that changes something, whichever way the user
 * logged in.
 */

import { failureText } from "./errors";
import type { Gender } from "./gender";
import { tg } from "./telegram";

export type AuthResult = { first_name: string; garmin_linked: boolean; gender?: Gender };

/** Telegram vouches for this person, but they aren't an approved user (403). */
export class NotMemberError extends Error {}

/** The website session is gone (logged out, expired, or ended elsewhere): show the login screen. */
export class LoggedOutError extends Error {}

/** The API's own words for a refused request (wrong password, weak password, too many attempts). */
export class ApiError extends Error {
  constructor(readonly status: number, message: string) {
    super(message);
  }
}

const SAME_SITE = { "X-Requested-With": "garmin-ai" };

let token: string | null = null;

export async function authenticate(): Promise<AuthResult> {
  if (!tg) throw new Error("not inside Telegram");
  const res = await fetch("/api/auth", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ init_data: tg.initData }),
  });
  if (res.status === 403) throw new NotMemberError();
  if (!res.ok) throw new Error(`auth failed: ${res.status}`);
  const body = (await res.json()) as AuthResult & { token: string };
  token = body.token;
  return { first_name: body.first_name, garmin_linked: body.garmin_linked, gender: body.gender };
}

/**
 * One tab at a time. Two tabs sending the same refresh token look to the
 * server like a stolen one, and it ends the session. The next tab waits, and
 * then sends the new cookie. Old browsers have no locks, and just send.
 */
async function takeTurns(send: () => Promise<Response>): Promise<Response> {
  return navigator.locks ? await navigator.locks.request("web-refresh", send) : send();
}

/** Several requests can hit a 401 at once: they share one refresh, since each refresh retires the token before it. */
let refreshing: Promise<boolean> | null = null;

function refreshWebSession(): Promise<boolean> {
  refreshing ??= takeTurns(() => fetch("/api/web/auth/refresh", { method: "POST", headers: SAME_SITE }))
    .then((res) => res.ok)
    .catch(() => false)
    .finally(() => (refreshing = null));
  return refreshing;
}

export async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const send = () =>
    fetch(path, {
      ...init,
      headers: {
        ...(init.headers as Record<string, string>),
        ...SAME_SITE,
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
    });

  let res = await send();
  if (res.status === 401 && tg) {
    // The hour is up (or the page slept): one fresh login, one retry.
    await authenticate();
    res = await send();
  } else if (res.status === 401) {
    if (!(await refreshWebSession())) throw new LoggedOutError();
    res = await send();
    if (res.status === 401) throw new LoggedOutError();
  }
  if (res.status === 403) throw new NotMemberError();
  if (!res.ok) {
    // A refusal the API worded for the member (Hebrew) is shown as it is.
    const detail = (await res.json().catch(() => ({}))).detail;
    if (typeof detail === "string" && /[\u0590-\u05FF]/.test(detail)) throw new ApiError(res.status, detail);
    throw new Error(`${path}: ${res.status}`);
  }
  if (res.status === 204) return undefined as T;
  return (await res.json()) as T;
}

export function apiGet<T>(path: string): Promise<T> {
  return request<T>(path);
}

/** The same, with a JSON body - for the few things the page changes (marking notifications read, asking for a sync). */
export function apiPost<T>(path: string, body: unknown = {}): Promise<T> {
  return request<T>(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

// --- the website's login ---------------------------------------------------

export type WebMe = {
  user_id: number;
  display_name: string;
  email: string | null;
  garmin_linked: boolean;
  is_admin?: boolean;
  gender?: Gender;
};

/** Who is logged in, or LoggedOutError. Called once on load, outside Telegram. */
export function webMe(): Promise<WebMe> {
  return apiGet<WebMe>("/api/web/me");
}

/** The login routes answer with their own errors, which the forms show as they are. */
async function authPost(path: string, body: unknown): Promise<string> {
  const res = await fetch(`/api/web/auth/${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...SAME_SITE },
    body: JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new ApiError(res.status, describe(res.status, data.detail));
  return data.status as string;
}

/** A message a person can act on. Pydantic's own validation errors arrive as a list. */
function describe(status: number, detail: unknown): string {
  if (typeof detail === "string" && /[\u0590-\u05FF]/.test(detail)) return detail; // already Hebrew, from the API
  switch (status) {
    case 401:
      return "מייל או סיסמה שגויים.";
    case 403:
      return "הבקשה שלך עדיין ממתינה לאישור.";
    case 429:
      return "יותר מדי ניסיונות. אפשר לנסות שוב בעוד כמה דקות.";
    case 400:
      return "הקישור לא תקף או שפג תוקפו.";
    case 422:
      return "יש לבדוק את הפרטים שהוזנו.";
    default:
      return "משהו השתבש. אפשר לנסות שוב.";
  }
}

export const webAuth = {
  login: (email: string, password: string) => authPost("login", { email, password }),
  register: (email: string, password: string, display_name: string, accept_terms: boolean) =>
    authPost("register", { email, password, display_name, accept_terms }),
  verify: (token: string) => authPost("verify", { token }),
  forgot: (email: string) => authPost("password/forgot", { email }),
  /** The address our emails come from (null: this server sends none). */
  sender: () => apiGet<{ email: string | null }>("/api/web/auth/sender").then((r) => r.email),
  reset: (token: string, password: string) => authPost("password/reset", { token, password }),
  link: (token: string, email: string, password: string, display_name: string) =>
    authPost("link", { token, email, password, display_name }),
  logout: () => authPost("logout", {}),
  logoutEverywhere: () => authPost("logout-all", {}),
};

/**
 * "Continue in Telegram": the bot, plus a one-time code when this account
 * has no Telegram yet (the bot then asks before joining it).
 *
 * A tab is opened at once, inside the click, and pointed at the link when it
 * arrives: a tab opened after waiting for the server is what popup blockers stop.
 */
export async function openTelegram(): Promise<void> {
  const tab = window.open("about:blank", "_blank");
  if (tab) tab.opener = null;
  try {
    const { url } = await apiPost<{ url: string }>("/api/web/auth/telegram-link");
    if (tab) tab.location.href = url;
    else window.location.href = url;
  } catch (err) {
    tab?.close();
    throw err;
  }
}

// --- the coach chat (website only) ------------------------------------------

export type ChatMessage = {
  id: number;
  role: "user" | "assistant";
  content: string;
  channel: "telegram" | "web" | "system";
  created_at: string;
};

export type CardDay = { date: string; label: string };

export type BuilderSport = {
  key: string;
  emoji: string;
  label: string;
  focus: { key: string; label: string }[];
  /** Metres, for sports that can be built by distance. */
  distance: { min: number; max: number } | null;
};
export type BuilderOptions = {
  sports: BuilderSport[];
  durations: number[];
  minutes: { min: number; max: number };
  days: CardDay[];
};
export type BuildRequest = { sport: string; mode: "t" | "d"; amount: number; focus: string; day?: string };

export type WorkoutCardItem = {
  id: number;
  name: string;
  sport: string;
  emoji: string;
  minutes: number | null;
  day: string | null;
  text: string;
  can_send: boolean;
  /** Formats it can be downloaded as: "fit" (via Garmin) and trainer files. */
  files: WorkoutFormat[];
  status?: string;
};

/** created_at: when the coach proposed it (UTC, no zone, like a message's). */
export type ChatCard = { key: string; created_at: string } & (
  /** `buttons` (the first is the main one) when it is not the old weekly template, with the id they act on. */
  | { kind: "plan"; title: string; text: string; proposal_id?: string; buttons?: { action: CardAction; label: string }[] }
  | ({ kind: "workout"; days: CardDay[] } & WorkoutCardItem)
  | { kind: "week"; proposal_id: string; title: string; workouts: WorkoutCardItem[] }
);

export type CardAction =
  | "plan_approve" | "plan_discard"
  | "workout_save" | "workout_send" | "workout_discard"
  | "week_all" | "week_keep" | "week_drop"
  | "program_approve" | "program_discard" | "review_accept" | "review_keep";

/** This month's AI quota in tokens, estimated from its cost. `renews` is a date. */
export type Quota = { blocked: boolean; limit: number; used: number; left: number; renews: string };

export type JobResult = {
  /** What the ring in the coach chat shows. */
  usage?: Quota;
  ok: boolean;
  reply?: string;
  message?: string;
  tools?: string[];
  file?: { name: string; type: string; data: string };
};

export type WorkoutFormat = "fit" | "zwo" | "erg" | "mrc";

export const chat = {
  history: (before?: number) =>
    apiGet<{ messages: ChatMessage[]; more: boolean }>(`/api/chat/history${before ? `?before=${before}` : ""}`),
  /** Lines written since `after` - in Telegram, or by the coach on its own. */
  newer: (after: number) => apiGet<{ messages: ChatMessage[]; more: boolean }>(`/api/chat/history?after=${after}`),
  cards: () => apiGet<{ cards: ChatCard[] }>("/api/chat/cards"),
  builder: () => apiGet<BuilderOptions>("/api/chat/builder"),
  build: (request: BuildRequest) => apiPost<{ job: string }>("/api/chat/build", request),
  send: (text: string) => apiPost<{ job: string }>("/api/chat/send", { text }),
  act: (action: CardAction, extra: { workout_id?: number; day?: string; proposal_id?: string } = {}) =>
    apiPost<{ job: string }>("/api/chat/card", { action, ...extra }),
  job: (id: string) =>
    apiGet<{ state: "pending"; text?: string } | { state: "done"; result: JobResult }>(`/api/chat/job/${id}`),
};

/**
 * Asks until the worker answers. Gives up after `timeoutMs` with a line the chat can show.
 * `onText` gets the coach's answer so far while it is written (empty: nothing to show yet).
 */
export async function waitForJob(id: string, timeoutMs = 5 * 60_000, onText?: (text: string) => void): Promise<JobResult> {
  const until = Date.now() + timeoutMs;
  let delay = 900;
  while (Date.now() < until) {
    await new Promise((r) => setTimeout(r, delay));
    delay = Math.min(delay + 300, 2500);
    try {
      const res = await chat.job(id);
      if (res.state === "done") return res.result;
      onText?.(res.text ?? "");
      if (res.text) delay = 400; // being written now: keep up with it
    } catch (err) {
      if (err instanceof LoggedOutError) throw err;
      // A blip on the way (the phone changed networks): keep asking.
    }
  }
  return { ok: false, message: "זה לוקח יותר מדי זמן. אפשר לרענן את הדף בעוד רגע, והתשובה תופיע בשיחה." };
}

// --- connecting Garmin from the website ----------------------------------------

/**
 * Logs in to Garmin through our server (it never stores the password) and
 * leaves the token for the worker. The API's own Hebrew message on failure.
 */
export async function connectGarmin(email: string, password: string, summaryHour: number | null): Promise<void> {
  const send = () =>
    fetch("/api/garmin/connect", {
      method: "POST",
      headers: { "Content-Type": "application/json", ...SAME_SITE },
      body: JSON.stringify({ email, password, summary_hour: summaryHour }),
    });
  let res = await send();
  if (res.status === 401 && (await refreshWebSession())) res = await send();
  if (res.status === 401) throw new LoggedOutError();
  if (res.ok) return;
  const data = await res.json().catch(() => ({}));
  throw new ApiError(res.status, describe(res.status, data.detail));
}

/** After connectGarmin: true once the worker has stored the token, false if it took too long. */
export async function waitForGarmin(timeoutMs = 90_000): Promise<boolean> {
  const until = Date.now() + timeoutMs;
  while (Date.now() < until) {
    await new Promise((r) => setTimeout(r, 1500));
    try {
      if ((await webMe()).garmin_linked) return true;
    } catch {
      // A blip; keep waiting.
    }
  }
  return false;
}

// --- the settings page -----------------------------------------------------------

export type Settings = {
  daily_summary_hour: number | null;
  weekly_summary_day: number | null;
  weekly_summary_hour: number | null;
  notify_post_workout: boolean;
  notify_anomalies: boolean;
  /** What sleep debt is measured against; 480 (8 hours) unless the user changed it. */
  sleep_target_minutes: number;
  /** From the Garmin profile; the choice below wins over it, null = follow Garmin. */
  gender_garmin: Gender;
  gender_choice: "male" | "female" | "none" | null;
  telegram_linked: boolean;
  email: string | null;
  garmin: { linked: boolean; paused: boolean; last_sync_at: string | null };
};
export type CoachProfile = { profile: Record<string, unknown>; notes: { id: number; text: string }[] };
export type SettingsAction = "delete_note" | "clear_notes" | "pause_garmin" | "resume_garmin";

export type WidgetKeyStatus = { active: boolean; last_used_at: string | null };

/** The key of the iPhone lock screen widget. The key itself is answered once, when it is made. */
export const widgetApi = {
  status: () => apiGet<WidgetKeyStatus>("/api/widget/key"),
  create: () => apiPost<{ key: string }>("/api/widget/key"),
  revoke: () => apiPost<WidgetKeyStatus>("/api/widget/key/revoke"),
};

export const settingsApi = {
  get: () => apiGet<Settings>("/api/settings"),
  save: (changes: Partial<Settings>) =>
    request<Settings>("/api/settings", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(changes),
    }),
  profile: () => apiGet<CoachProfile>("/api/settings/profile"),
  usage: () => apiGet<{ job: string }>("/api/settings/usage"),
  act: (action: SettingsAction, note_id?: number) =>
    apiPost<{ job: string }>("/api/settings/action", { action, note_id }),
  /** Throws ApiError with "password" or "confirm" when the API refuses. */
  deleteAccount: async (password: string, confirm: string) => {
    const send = () =>
      fetch("/api/settings/delete", {
        method: "POST",
        headers: { "Content-Type": "application/json", ...SAME_SITE },
        body: JSON.stringify({ password, confirm }),
      });
    let res = await send();
    if (res.status === 401 && (await refreshWebSession())) res = await send();
    if (res.status === 401) throw new LoggedOutError();
    if (!res.ok) {
      const detail = (await res.json().catch(() => ({}))).detail;
      const message =
        detail === "password" ? "הסיסמה לא נכונה."
        : detail === "confirm" ? "צריך להקליד את המילה מחק."
        : res.status === 429 ? "יותר מדי ניסיונות. אפשר לנסות שוב בעוד שעה."
        : "לא הצלחתי למחוק. אפשר לנסות שוב.";
      throw new ApiError(res.status, message);
    }
    return (await res.json()) as { job: string };
  },
};

// --- the training week, calories and manual workouts -------------------------------

export type PickDay = { date: string; label: string };
export type DoneItem = {
  id: number;
  label: string;
  name: string;
  sport: string;
  start: string;
  seconds: number;
  minutes: number | null;
  km: number | null;
  manual: boolean;
};
export type PlannedItem = {
  id: number;
  name: string;
  sport: string;
  /** The workout that fulfilled it, once it was done. */
  activity: DoneItem | null;
  emoji: string;
  state: "planned" | "done" | "missed";
  on_watch: boolean;
  can_send: boolean;
  files: WorkoutFormat[];
};
export type ScheduleDay = {
  date: string;
  name: string;
  short: string;
  is_today: boolean;
  is_past: boolean;
  done: DoneItem[];
  planned: PlannedItem[];
  template: { label: string; title: string; rest: boolean }[];
};
export type Schedule = { offset: number; can_prev: boolean; can_next: boolean; days: ScheduleDay[]; pick_days: PickDay[] };

export type CalorieDay =
  | { tracking: false; reminders: number[] }
  | {
      tracking: true;
      target: number;
      consumed: number;
      entries: { id: number; calories: number; at: string }[];
      burned: number | null;
      burn_source: "garmin" | "manual" | "none";
      burn_provisional: boolean;
      weekly_average: number | null;
      reminders: number[];
    };

export type ManualData = {
  types: { key: string; label: string; distance: boolean; swim: boolean }[];
  days: { offset: number; label: string }[];
  /** How hard it felt, as four choices (perceived effort 1-10). */
  efforts: { value: number; label: string }[];
  default_effort: number;
  recent: { id: number; label: string; day: string; minutes: number; distance_m: number | null }[];
};

/** What a step of a planned workout asks for. Pace is seconds per km, and `low` is the faster end. */
export type WorkoutTarget = { type: string; low?: number | null; high?: number | null; zone?: number | null };
export type TimedStep = {
  kind: "warmup" | "interval" | "recovery" | "rest" | "cooldown" | "other";
  end: "time" | "distance" | "lap_button"; seconds?: number | null; meters?: number | null;
  target?: WorkoutTarget | null; stroke?: string | null; note?: string | null;
};
export type RepeatStep = { kind: "repeat"; times: number; steps: WorkoutStep[] };
export type ExerciseStep = {
  kind: "exercise"; exercise: string; sets: number; reps?: number | null; seconds?: number | null;
  weight_kg?: number | null; rest_seconds: number; note?: string | null;
};
export type WorkoutStep = TimedStep | RepeatStep | ExerciseStep;
export type WorkoutSpec = { sport: string; name: string; steps: WorkoutStep[]; [other: string]: unknown };
export type WorkoutDetail = {
  id: number; name: string; sport: string; status: "draft" | "planned" | "sent"; day: string | null; minutes: number | null;
  text: string; spec: WorkoutSpec; targets: string[]; ends: string[]; pick_days: PickDay[]; can_send: boolean; files: WorkoutFormat[];
};

export type PlannerAction =
  | "workout_edit" | "workout_move" | "workout_send" | "workout_delete" | "workout_file"
  | "cal_target" | "cal_add" | "cal_delete" | "cal_burn" | "cal_burn_average" | "cal_reminders"
  | "manual_add" | "manual_delete"
  | "race_save" | "race_delete";

/** Queues a change in the worker and waits for its answer (a Garmin call can take a few seconds). */
export async function planner(action: PlannerAction, params: Record<string, unknown> = {}): Promise<JobResult> {
  try {
    const { job } = await apiPost<{ job: string }>("/api/planner/action", { action, ...params });
    return await waitForJob(job, 90_000);
  } catch (err) {
    if (err instanceof LoggedOutError) throw err;
    return { ok: false, message: failureText(err, "לא הצלחתי לשמור. כדאי לבדוק את החיבור ולנסות שוב.") };
  }
}

/**
 * A workout as a file. The worker builds it (a .fit comes from Garmin, so
 * it can take a few seconds) and returns it in the job result; the browser
 * saves it from memory, so no file ever sits on the server.
 */
export async function downloadWorkout(workoutId: number, format: WorkoutFormat): Promise<JobResult> {
  const result = await planner("workout_file", { workout_id: workoutId, format });
  if (!result.ok || !result.file) return result;
  const bytes = Uint8Array.from(atob(result.file.data), (c) => c.charCodeAt(0));
  const url = URL.createObjectURL(new Blob([bytes], { type: result.file.type }));
  const link = document.createElement("a");
  link.href = url;
  link.download = result.file.name;
  document.body.appendChild(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10_000);
  return result;
}
