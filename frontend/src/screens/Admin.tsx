/**
 * The owner's dashboard: how many members, how active, when the service is
 * busy, and what the coach costs - per member and in total.
 *
 * Only for admins: the button that opens it shows for them alone, and the
 * API checks again on every request (routers/admin.py). The numbers are
 * built by the worker and kept a minute, so moving between the screens is
 * cheap; "רענן" waits for the next minute's numbers.
 *
 * It shows counts and times only - never what anyone wrote to the coach,
 * and never anyone's health data.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { apiGet, apiPost, LoggedOutError, waitForJob } from "../api";
import { base, Chart, type Palette } from "../charts/Chart";
import type { ChartOption } from "../charts/echarts";
import { GlassSegmented } from "../components/GlassSegmented";
import { Card, Stat } from "../components/ui";
import "./admin.css";

export type Section = "overview" | "users" | "ai" | "activity" | "server" | "issues" | "feedback" | "audit";
type Days = 7 | 30 | 90;

const SECTIONS: readonly { key: Section; label: string }[] = [
  { key: "overview", label: "סקירה" },
  { key: "users", label: "משתמשים" },
  { key: "ai", label: "AI" },
  { key: "activity", label: "עומס" },
  { key: "server", label: "שרת" },
  { key: "issues", label: "תקלות" },
  { key: "feedback", label: "משוב" },
  { key: "audit", label: "אבטחה" },
];
const RANGES: { key: `${Days}`; label: string }[] = [
  { key: "7", label: "7 ימים" },
  { key: "30", label: "30 יום" },
  { key: "90", label: "90 יום" },
];

const KIND_LABELS: Record<string, string> = {
  chat: "שיחה עם המאמן",
  daily_summary: "סיכום יומי",
  weekly_summary: "סיכום שבועי",
  post_workout: "אחרי אימון",
  anomaly: "חריגה במדדים",
};
const CHANNEL_LABELS: Record<string, string> = { bot: "בוט", miniapp: "מיני־אפ", web: "אתר", watch: "שעון" };
const WEEKDAYS = ["ראשון", "שני", "שלישי", "רביעי", "חמישי", "שישי", "שבת"];

// --- formatting -------------------------------------------------------------------

const nf = new Intl.NumberFormat("he-IL");
const num = (n: number) => nf.format(n);
function compact(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 10_000) return `${Math.round(n / 1000)}K`;
  if (n >= 1000) return `${(n / 1000).toFixed(1)}K`;
  return String(n);
}
const usd = (n: number) => `$${n < 1 ? n.toFixed(3) : n.toFixed(2)}`;
function ago(iso: string | null): string {
  if (!iso) return "—";
  const minutes = Math.round((Date.now() - new Date(iso).getTime()) / 60_000);
  if (minutes < 60) return minutes <= 1 ? "עכשיו" : `לפני ${minutes} דק'`;
  const hours = Math.round(minutes / 60);
  if (hours < 48) return `לפני ${hours} שע'`;
  return `לפני ${Math.round(hours / 24)} ימים`;
}
const shortDate = (iso: string) => {
  const [, m, d] = iso.split("-");
  return `${Number(d)}.${Number(m)}`;
};

/** An axis from zero to a round number that holds `top`, in about five steps. */
function roundScale(top: number): { min: number; max: number; interval: number } {
  const rough = Math.max(top, 0.01) / 5;
  const ten = 10 ** Math.floor(Math.log10(rough));
  const interval = [1, 2, 5, 10].map((k) => k * ten).find((k) => k >= rough)!;
  return { min: 0, max: Math.ceil(top / interval - 1e-9) * interval, interval };
}

// --- loading a report ---------------------------------------------------------------

type State<T> = { status: "loading" } | { status: "error"; message: string } | { status: "ready"; data: T };

function useReport<T>(section: Section, days: Days, attempt: number): State<T> {
  return useAdminJson<T>(`/api/admin/report?section=${section}&days=${days}`, attempt);
}

/** A report from the cache, or from the worker when it has to be built. */
function useAdminJson<T>(url: string, attempt: number): State<T> {
  const [state, setState] = useState<State<T>>({ status: "loading" });
  useEffect(() => {
    let alive = true;
    setState({ status: "loading" });
    (async () => {
      const answer = await apiGet<{ report?: T; job?: string }>(url);
      if (answer.report) return answer.report;
      const result = (await waitForJob(answer.job!, 90_000)) as { ok: boolean; message?: string; report?: T };
      if (!result.ok || !result.report) throw new Error(result.message || "הדוח לא נטען.");
      return result.report;
    })()
      .then((data) => alive && setState({ status: "ready", data }))
      .catch((err) => {
        if (err instanceof LoggedOutError) window.location.reload();
        else if (alive) setState({ status: "error", message: err instanceof Error ? err.message : "הדוח לא נטען." });
      });
    return () => {
      alive = false;
    };
  }, [url, attempt]);
  return state;
}

type WriteResult = { ok: boolean; message?: string; name?: string };

/** One of the owner's actions, done by the worker (routers/admin.py); the answer in words. */
async function adminWrite(path: string, body?: unknown): Promise<WriteResult> {
  try {
    const { job } = await apiPost<{ job: string }>(path, body);
    return (await waitForJob(job, 60_000)) as WriteResult;
  } catch (err) {
    if (err instanceof LoggedOutError) window.location.reload();
    return { ok: false, message: err instanceof Error && err.message ? err.message : "הפעולה לא הצליחה. אפשר לנסות שוב." };
  }
}

function Loading() {
  return (
    <div className="admin-grid">
      {[0, 1, 2, 3].map((i) => (
        <div key={i} className="skeleton" style={{ height: 120 }} />
      ))}
    </div>
  );
}

// --- the page ---------------------------------------------------------------------

export function Admin({ initial = "overview" }: { initial?: Section }) {
  const [section, setSection] = useState<Section>(initial);
  const [days, setDays] = useState<Days>(30);
  const [attempt, setAttempt] = useState(0);
  const retry = useCallback(() => setAttempt((a) => a + 1), []);
  const tabs = useRef<HTMLDivElement>(null);
  // On a phone the chosen tab may be past the edge of the scrolling row: bring it into view.
  useEffect(() => {
    tabs.current?.querySelector('[aria-selected="true"]')?.scrollIntoView({ inline: "center", block: "nearest" });
  }, [section]);

  return (
    <main className="app admin-page">
      {/* Not PageHeader: its Garmin sync line is about the owner's own watch, not the service. */}
      <header className="page-header admin-header">
        <h1 className="page-title">לוח ניהול</h1>
        <p className="page-subtitle">מתעדכן כל דקה · רק מספרים וזמנים, בלי תוכן שיחות ובלי נתוני בריאות</p>
      </header>
      <div className="admin-controls">
        {/* Eight screens don't fit a phone: the row scrolls sideways instead of squeezing the labels. */}
        <div className="admin-tabs" ref={tabs}>
          <GlassSegmented<Section> options={SECTIONS} value={section} onChange={setSection} label="מסך" role="tablist" />
        </div>
        {section !== "overview" && (
          <GlassSegmented
            options={RANGES}
            value={`${days}` as `${Days}`}
            onChange={(k) => setDays(Number(k) as Days)}
            label="טווח"
            size="sm"
          />
        )}
        <button className="admin-refresh" onClick={retry}>רענן</button>
      </div>
      {section === "overview" && <Overview attempt={attempt} retry={retry} open={setSection} />}
      {section === "users" && <Users days={days} attempt={attempt} retry={retry} />}
      {section === "ai" && <Ai days={days} attempt={attempt} retry={retry} />}
      {section === "activity" && <Activity days={days} attempt={attempt} retry={retry} />}
      {section === "server" && <Server days={days} attempt={attempt} retry={retry} />}
      {section === "issues" && <Issues days={days} attempt={attempt} retry={retry} />}
      {section === "feedback" && <Feedback days={days} attempt={attempt} retry={retry} />}
      {section === "audit" && <Audit days={days} attempt={attempt} retry={retry} />}
    </main>
  );
}

function Failed({ message, retry }: { message: string; retry(): void }) {
  return (
    <Card caption={message} title="לא הצלחתי לטעון">
      <button className="admin-refresh" onClick={retry}>לנסות שוב</button>
    </Card>
  );
}

// --- overview ---------------------------------------------------------------------

type OverviewReport = {
  users: { total: number; new_7d: number; telegram: number; web: number; garmin: number };
  active: { today: number; d7: number; d30: number };
  messages_today: number;
  tokens: { today: number; month: number };
  cost: { today: number; month: number; budget: number };
  days: { date: string; active: number; messages: number; tokens: number; cost: number }[];
  newest: { id: number; name: string; joined: string | null; telegram: boolean; web: boolean }[];
  issues: { open: number; critical: number };
  feedback: { new: number };
  requests: number;
};

function Overview({ attempt, retry, open }: { attempt: number; retry(): void; open(s: Section): void }) {
  const state = useReport<OverviewReport>("overview", 30, attempt);
  const trend = useCallback(
    (p: Palette): ChartOption => {
      if (state.status !== "ready") return {};
      const d = state.data.days;
      return {
        ...base(p),
        legend: { top: 0, textStyle: { color: p.muted } },
        grid: { left: 36, right: 40, top: 34, bottom: 24 },
        xAxis: { type: "category", axisLabel: { color: p.muted }, data: d.map((x) => shortDate(x.date)), axisLine: { lineStyle: { color: p.line } } },
        yAxis: [
          { type: "value", axisLabel: { color: p.muted }, minInterval: 1, splitLine: { lineStyle: { color: p.line } } },
          { type: "value", splitLine: { show: false }, axisLabel: { color: p.muted, formatter: (v: number) => compact(v) } },
        ],
        series: [
          { name: "פעילים", type: "bar", data: d.map((x) => x.active), itemStyle: { color: p.accent, borderRadius: 4 } },
          { name: "הודעות", type: "bar", data: d.map((x) => x.messages), itemStyle: { color: p.sport.running, borderRadius: 4 } },
          { name: "טוקנים", type: "line", yAxisIndex: 1, smooth: true, symbol: "none", smoothMonotone: "x", data: d.map((x) => x.tokens), lineStyle: { color: p.sport.swimming, width: 2 }, itemStyle: { color: p.sport.swimming } },
        ],
      };
    },
    [state],
  );
  if (state.status === "loading") return <Loading />;
  if (state.status === "error") return <Failed message={state.message} retry={retry} />;
  const r = state.data;
  const budgetShare = r.cost.budget ? r.cost.month / r.cost.budget : 0;
  return (
    <div className="admin-grid">
      <Stat icon="heart" tone="var(--accent)" label="משתמשים" value={num(r.users.total)} sub={`${r.users.new_7d} חדשים השבוע · ${r.users.garmin} מחוברים ל־Garmin`} />
      <Stat icon="pulse" tone="var(--sport-running)" label="פעילים היום" value={num(r.active.today)} sub={`${r.active.d7} ב־7 ימים · ${r.active.d30} ב־30 יום`} />
      <Stat icon="chat" tone="var(--sport-cycling)" label="הודעות למאמן היום" value={num(r.messages_today)} sub={`בוט ${r.users.telegram} · אתר ${r.users.web} משתמשים`} />
      <Stat
        icon="zap"
        tone="var(--sport-swimming)"
        label="טוקנים החודש"
        value={compact(r.tokens.month)}
        sub={`היום ${compact(r.tokens.today)}`}
      />
      <Stat
        icon="gauge"
        tone={budgetShare > 0.8 ? "var(--warn)" : "var(--sport-walking)"}
        label="עלות AI החודש"
        value={usd(r.cost.month)}
        sub={`${Math.round(budgetShare * 100)}% מתקציב של ${usd(r.cost.budget)} · היום ${usd(r.cost.today)}`}
      />
      <Stat
        icon="alert"
        tone={r.issues.critical ? "var(--bad)" : r.issues.open ? "var(--warn)" : "var(--good)"}
        label="תקלות פתוחות"
        value={num(r.issues.open)}
        sub={r.issues.critical ? `${r.issues.critical} קריטיות שלא אושרו` : r.issues.open ? "אזהרות בלבד" : "הכל תקין"}
        onClick={() => open("issues")}
      />
      <Stat
        icon="chat"
        tone={r.feedback.new ? "var(--accent)" : "var(--sport-walking)"}
        label="משוב חדש"
        value={num(r.feedback.new)}
        sub={r.feedback.new ? "מחכה לקריאה" : "אין משוב שלא נקרא"}
        onClick={() => open("feedback")}
      />
      <Stat
        icon="bell"
        tone={r.requests ? "var(--warn)" : "var(--sport-walking)"}
        label="בקשות הצטרפות"
        value={num(r.requests)}
        sub={r.requests ? "ממתינות לאישור שלך" : "אין בקשות ממתינות"}
        onClick={() => open("users")}
      />
      <Card className="admin-wide" title="14 הימים האחרונים" explain="adminDays">
        <Chart build={trend} height={240} />
      </Card>
      <Card className="admin-wide" title="הצטרפו לאחרונה" caption="חמשת המשתמשים האחרונים שהצטרפו, ומאיפה.">
        <ul className="admin-list">
          {r.newest.map((u) => (
            <li key={u.id}>
              <span>{u.name}</span>
              <span className="muted">{[u.telegram && "בוט", u.web && "אתר"].filter(Boolean).join(" · ")} · {ago(u.joined)}</span>
            </li>
          ))}
        </ul>
      </Card>
    </div>
  );
}

// --- users ------------------------------------------------------------------------

type UserRow = {
  id: number;
  name: string;
  username: string | null;
  email: string | null;
  telegram: boolean;
  web: boolean;
  active: boolean;
  admin: boolean;
  joined: string | null;
  daily_limit: number;
  last_active: string | null;
  requests: number;
  channels_used: string[];
  messages: number;
  tokens: number;
  cost: number;
  calls: number;
  garmin: { linked: boolean; last_sync: string | null; error: string | null } | null;
  blocked: boolean;
  custom_limit: boolean;
};
type Requests = {
  telegram: { chat_id: number; name: string | null; username: string | null; requested_at: string | null }[];
  web: { id: number; name: string | null; email: string; requested_at: string | null }[];
};
type UsersReport = { users: UserRow[]; requests: Requests; default_limit: number; max_users: number };
type SortKey = "name" | "last_active" | "requests" | "messages" | "tokens" | "cost" | "joined";

function Users({ days, attempt, retry }: { days: Days; attempt: number; retry(): void }) {
  const state = useReport<UsersReport>("users", days, attempt);
  const [member, setMember] = useState<number | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [sort, setSort] = useState<{ key: SortKey; down: boolean }>({ key: "cost", down: true });

  const rows = useMemo(() => {
    if (state.status !== "ready") return [];
    const q = query.trim().toLowerCase();
    const picked = state.data.users.filter(
      (u) =>
        !q ||
        u.name.toLowerCase().includes(q) ||
        (u.username ?? "").toLowerCase().includes(q.replace(/^@/, "")) ||
        (u.email ?? "").toLowerCase().includes(q),
    );
    const value = (u: UserRow): string | number => {
      const v = u[sort.key];
      return v === null || v === undefined ? "" : (v as string | number);
    };
    return [...picked].sort((a, b) => {
      const x = value(a);
      const y = value(b);
      const c = x < y ? -1 : x > y ? 1 : 0;
      return sort.down ? -c : c;
    });
  }, [state, query, sort]);

  if (member !== null)
    return (
      <Member
        id={member}
        days={days}
        attempt={attempt}
        retry={retry}
        back={(said) => {
          setMember(null);
          setNotice(said ?? null);
        }}
      />
    );
  if (state.status === "loading") return <Loading />;
  if (state.status === "error") return <Failed message={state.message} retry={retry} />;

  const head = (key: SortKey, label: string) => (
    <th>
      <button
        className={sort.key === key ? "sorted" : ""}
        onClick={() => setSort((s) => ({ key, down: s.key === key ? !s.down : true }))}
      >
        {label}
        {sort.key === key ? (sort.down ? " ↓" : " ↑") : ""}
      </button>
    </th>
  );

  const r = state.data;
  const waiting = r.requests.telegram.length + r.requests.web.length;
  return (
    <div className="admin-grid">
      {notice && <p className="admin-notice admin-span" role="status">{notice}</p>}
      {waiting > 0 && <RequestsCard requests={r.requests} room={r.max_users - r.users.length} retry={retry} say={setNotice} />}
    <Card className="admin-wide" title={`משתמשים (${rows.length})`} caption={`בקשות, הודעות, טוקנים ועלות - ב־${days} הימים האחרונים. לחיצה על כותרת ממיינת.`}>
      <input
        className="admin-search"
        type="search"
        placeholder="חיפוש לפי שם, @משתמש או אימייל"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
      />
      <div className="admin-table-wrap">
        <table className="admin-table">
          <thead>
            <tr>
              {head("name", "משתמש")}
              <th>ערוצים</th>
              {head("joined", "הצטרף")}
              {head("last_active", "פעיל לאחרונה")}
              {head("requests", "בקשות")}
              {head("messages", "הודעות")}
              {head("tokens", "טוקנים")}
              {head("cost", "עלות")}
              <th>מכסה יומית</th>
              <th>Garmin</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((u) => (
              <tr key={u.id} className={u.active ? "" : "inactive"}>
                <td>
                  <div className="admin-user">
                    <button className="admin-link" onClick={() => setMember(u.id)}>{u.name}</button>
                    {u.admin && <span className="admin-badge">אדמין</span>}
                    {(!u.active || u.blocked) && <span className="admin-badge warn">חסום</span>}
                  </div>
                  {u.username && !u.name.startsWith("@") && <div className="muted small" dir="ltr">@{u.username}</div>}
                  {u.email && <div className="muted small" dir="ltr">{u.email}</div>}
                </td>
                <td>
                  {(u.channels_used.length ? u.channels_used : [u.telegram && "bot", u.web && "web"].filter(Boolean) as string[])
                    .map((c) => CHANNEL_LABELS[c] ?? c)
                    .join(" · ")}
                </td>
                <td className="num">{u.joined ? shortDate(u.joined.slice(0, 10)) : "—"}</td>
                <td>{ago(u.last_active)}</td>
                <td className="num">{num(u.requests)}</td>
                <td className="num">{num(u.messages)}</td>
                <td className="num">{compact(u.tokens)}</td>
                <td className="num">{usd(u.cost)}</td>
                <td className="num">{u.blocked ? "0" : u.daily_limit}{u.custom_limit && !u.blocked ? " (אישי)" : ""}</td>
                <td>
                  {!u.garmin ? (
                    <span className="muted">לא מחובר</span>
                  ) : !u.garmin.linked ? (
                    <span className="muted">נותק</span>
                  ) : u.garmin.error ? (
                    <span className="admin-badge warn" title={u.garmin.error}>שגיאה · {ago(u.garmin.last_sync)}</span>
                  ) : (
                    <span>{ago(u.garmin.last_sync)}</span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
    </div>
  );
}

function RequestsCard({ requests, room, retry, say }: { requests: Requests; room: number; retry(): void; say(text: string): void }) {
  const [busy, setBusy] = useState<string | null>(null);
  const decide = async (key: string, path: string, approve: boolean, who: string) => {
    if (!approve && !window.confirm(`לדחות את הבקשה של ${who}?`)) return;
    setBusy(key);
    const result = await adminWrite(path, { approve });
    setBusy(null);
    say(result.ok ? (approve ? `אושר: ${who}. נשלחה לו הודעה.` : `נדחה: ${who}. נשלחה לו הודעה.`) : (result.message ?? "לא הצליח. אפשר לנסות שוב."));
    if (result.ok) retry();
  };
  const row = (key: string, who: string, how: string, at: string | null, path: string) => (
    <li key={key}>
      <div>
        <strong>{who}</strong>
        <div className="muted small">{how} · {ago(at)}</div>
      </div>
      <div className="admin-actions">
        <button className="admin-button good" disabled={busy !== null || room <= 0} onClick={() => decide(key, path, true, who)}>
          {busy === key ? "רגע…" : "אישור"}
        </button>
        <button className="admin-button" disabled={busy !== null} onClick={() => decide(key, path, false, who)}>דחייה</button>
      </div>
    </li>
  );
  return (
    <Card
      className="admin-wide"
      title={`בקשות הצטרפות (${requests.telegram.length + requests.web.length})`}
      caption={room > 0 ? `יש מקום לעוד ${room}. המבקש מקבל הודעה על ההחלטה.` : "השירות מלא: אפשר לדחות, ולאשר רק אחרי שמתפנה מקום."}
    >
      <ul className="admin-list admin-requests">
        {requests.telegram.map((q) =>
          row(`t${q.chat_id}`, q.name || (q.username ? `@${q.username}` : `צ׳אט ${q.chat_id}`), q.username ? `טלגרם · @${q.username}` : "טלגרם", q.requested_at, `/api/admin/requests/telegram/${q.chat_id}`),
        )}
        {requests.web.map((q) => row(`w${q.id}`, q.name || q.email, `אתר · ${q.email}`, q.requested_at, `/api/admin/requests/web/${q.id}`))}
      </ul>
    </Card>
  );
}

// --- one member -------------------------------------------------------------------

type MemberReport =
  | { found: false }
  | {
      found: true;
      user: Pick<UserRow, "id" | "name" | "username" | "email" | "telegram" | "web" | "active" | "admin" | "joined" | "daily_limit"> & { blocked: boolean };
      default_limit: number;
      per_day: { date: string; requests: number; messages: number; tokens: number; cost: number }[];
      by_kind: { kind: string; tokens: number; cost: number; calls: number }[];
      garmin: { linked: boolean; linked_at: string | null; last_sync: string | null; error: string | null } | null;
      events: { at: string | null; event: string; label: string; ip: string | null }[];
      feedback_sent: number;
    };

function Member({ id, days, attempt, retry, back }: { id: number; days: Days; attempt: number; retry(): void; back(said?: string): void }) {
  const state = useAdminJson<MemberReport>(`/api/admin/member/${id}?days=${days}`, attempt);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [limit, setLimit] = useState("");
  const [confirm, setConfirm] = useState("");
  const chart = useCallback(
    (p: Palette): ChartOption => {
      if (state.status !== "ready" || !state.data.found) return {};
      const d = state.data.per_day;
      return {
        ...base(p),
        legend: { top: 0, textStyle: { color: p.muted } },
        grid: { left: 36, right: 40, top: 34, bottom: 24 },
        xAxis: { type: "category", axisLabel: { color: p.muted }, data: d.map((x) => shortDate(x.date)), axisLine: { lineStyle: { color: p.line } } },
        yAxis: [
          { type: "value", axisLabel: { color: p.muted }, minInterval: 1, splitLine: { lineStyle: { color: p.line } } },
          { type: "value", splitLine: { show: false }, axisLabel: { color: p.muted, formatter: (v: number) => compact(v) } },
        ],
        series: [
          { name: "בקשות", type: "bar", data: d.map((x) => x.requests), itemStyle: { color: p.accent, borderRadius: 4 } },
          { name: "הודעות", type: "bar", data: d.map((x) => x.messages), itemStyle: { color: p.sport.running, borderRadius: 4 } },
          { name: "טוקנים", type: "line", yAxisIndex: 1, smooth: true, symbol: "none", smoothMonotone: "x", data: d.map((x) => x.tokens), lineStyle: { color: p.sport.swimming, width: 2 }, itemStyle: { color: p.sport.swimming } },
        ],
      };
    },
    [state],
  );

  const run = async (path: string, body: unknown, said: string) => {
    setBusy(true);
    setNotice(null);
    const result = await adminWrite(path, body);
    setBusy(false);
    if (!result.ok) return setNotice(result.message ?? "לא הצליח. אפשר לנסות שוב.");
    setNotice(said);
    retry();
  };

  const header = (
    <div className="admin-member-top">
      <button className="admin-refresh admin-back" onClick={() => back()}>→ לכל המשתמשים</button>
    </div>
  );
  if (state.status === "loading") return <>{header}<Loading /></>;
  if (state.status === "error") return <>{header}<Failed message={state.message} retry={retry} /></>;
  if (!state.data.found) return <>{header}<Card title="המשתמש לא נמצא" caption="ייתכן שהחשבון נמחק." /></>;
  const r = state.data;
  const u = r.user;
  const totals = r.per_day.reduce((a, d) => ({ requests: a.requests + d.requests, messages: a.messages + d.messages, tokens: a.tokens + d.tokens, cost: a.cost + d.cost }), { requests: 0, messages: 0, tokens: 0, cost: 0 });
  const remove = async () => {
    setBusy(true);
    setNotice(null);
    const result = await adminWrite(`/api/admin/users/${u.id}/delete`, { confirm: confirm.trim() });
    setBusy(false);
    if (!result.ok) return setNotice(result.message ?? "המחיקה לא הצליחה.");
    back(`${result.name ?? u.name} נמחק/ה עם כל הנתונים.`);
    retry();
  };

  return (
    <>
      {header}
      <div className="admin-grid">
        <Card className="admin-wide" title={u.name} caption={[u.username && `@${u.username}`, u.email, u.telegram && "בוט", u.web && "אתר", u.joined && `הצטרף ${shortDate(u.joined.slice(0, 10))}`].filter(Boolean).join(" · ")}>
          <div className="admin-user">
            {u.admin && <span className="admin-badge">אדמין</span>}
            {u.blocked && <span className="admin-badge warn">חסום</span>}
            <span className="muted small">מכסה יומית: {u.blocked ? "0 (חסום)" : u.daily_limit === r.default_limit ? `${u.daily_limit} (ברירת מחדל)` : u.daily_limit}</span>
            <span className="muted small">· משובים ששלח: {num(r.feedback_sent)}</span>
          </div>
        </Card>
        {notice && <p className="admin-notice admin-span" role="status">{notice}</p>}
        <Stat icon="pulse" tone="var(--accent)" label={`בקשות ב־${days} ימים`} value={num(totals.requests)} />
        <Stat icon="chat" tone="var(--sport-cycling)" label="הודעות למאמן" value={num(totals.messages)} />
        <Stat icon="zap" tone="var(--sport-swimming)" label="טוקנים" value={compact(totals.tokens)} sub={usd(totals.cost)} />
        <Card className="admin-wide" title="פעילות לפי יום" explain="adminMember">
          <Chart build={chart} height={220} />
        </Card>
        <div className="admin-wide admin-pair">
        <Card title="טוקנים לפי שימוש" caption={`ב־${days} הימים האחרונים.`}>
          {r.by_kind.length === 0 ? (
            <p className="muted">לא היה שימוש ב־AI בטווח הזה.</p>
          ) : (
            <ul className="admin-list">
              {r.by_kind.map((k) => (
                <li key={k.kind}>
                  <span>{KIND_LABELS[k.kind] ?? k.kind}</span>
                  <span className="muted">{compact(k.tokens)} · {usd(k.cost)} · {num(k.calls)} קריאות</span>
                </li>
              ))}
            </ul>
          )}
        </Card>
        <Card title="Garmin" caption="מצב החיבור והסנכרון האחרון.">
          {!r.garmin ? (
            <p className="muted">לא מחובר.</p>
          ) : !r.garmin.linked ? (
            <p className="muted">החיבור נותק.</p>
          ) : (
            <>
              <p>סנכרון אחרון: {ago(r.garmin.last_sync)}</p>
              {r.garmin.error && <p className="admin-error">{r.garmin.error}</p>}
            </>
          )}
        </Card>
        </div>
        <Card className="admin-wide" title="יומן אבטחה" caption="30 האירועים האחרונים של החשבון.">
          {r.events.length === 0 ? (
            <p className="muted">אין אירועים.</p>
          ) : (
            <ul className="admin-list">
              {r.events.map((e, i) => (
                <li key={i}>
                  <span>{e.label}</span>
                  <span className="muted small">{e.at ? clock(e.at, true) : ""}{e.ip ? ` · ${e.ip}` : ""}</span>
                </li>
              ))}
            </ul>
          )}
        </Card>
        <Card className="admin-wide" title="פעולות" caption={u.admin ? "זה חשבון אדמין: אי אפשר לחסום או למחוק אותו מכאן." : "כל פעולה נרשמת ביומן האבטחה."}>
          {!u.admin && (
            <div className="admin-member-actions">
              <div className="admin-actions">
                <label className="admin-inline">
                  מכסת הודעות ביום
                  <input type="number" min={1} max={1000} inputMode="numeric" placeholder={String(u.daily_limit)} value={limit} onChange={(e) => setLimit(e.target.value)} />
                </label>
                <button
                  className="admin-button"
                  disabled={busy || !limit || Number(limit) < 1 || Number(limit) > 1000}
                  onClick={() => run(`/api/admin/users/${u.id}/limit`, { limit: Number(limit) }, `המכסה עודכנה ל־${limit} ביום.`).then(() => setLimit(""))}
                >
                  שמירה
                </button>
                {u.daily_limit !== r.default_limit && !u.blocked && (
                  <button className="admin-button" disabled={busy} onClick={() => run(`/api/admin/users/${u.id}/limit`, { limit: null }, "המכסה חזרה לברירת המחדל.")}>
                    ברירת מחדל ({r.default_limit})
                  </button>
                )}
              </div>
              <div className="admin-actions">
                {u.blocked ? (
                  <button className="admin-button good" disabled={busy} onClick={() => run(`/api/admin/users/${u.id}/limit`, { limit: null }, "החסימה בוטלה.")}>
                    ביטול חסימה
                  </button>
                ) : (
                  <button
                    className="admin-button warn"
                    disabled={busy}
                    onClick={() => window.confirm(`לחסום את ${u.name}? המאמן לא יענה לו עד שתבטל.`) && run(`/api/admin/users/${u.id}/limit`, { limit: 0 }, "המשתמש נחסם.")}
                  >
                    חסימה
                  </button>
                )}
              </div>
              <details className="admin-danger">
                <summary>מחיקת המשתמש…</summary>
                <p className="small">
                  המחיקה מוחקת את כל הנתונים של {u.name}, ואי אפשר לשחזר אותה. כדי לאשר, הקלד את השם: <strong>{u.name}</strong>
                </p>
                <div className="admin-actions">
                  <input className="admin-search" value={confirm} onChange={(e) => setConfirm(e.target.value)} placeholder={u.name} aria-label="הקלד את השם לאישור" />
                  <button className="admin-button bad" disabled={busy || confirm.trim() !== u.name} onClick={remove}>
                    מחיקה לצמיתות
                  </button>
                </div>
              </details>
            </div>
          )}
        </Card>
      </div>
    </>
  );
}

// --- AI usage ---------------------------------------------------------------------

type AiReport = {
  kinds: string[];
  daily: { date: string; tokens: Record<string, number>; cost: number; calls: number }[];
  totals: { input: number; output: number; cache_read: number; cache_write: number; cost: number; calls: number; users: number; cache_hit: number | null };
  by_model: { model: string; tokens: number; cost: number; calls: number }[];
  by_kind: { kind: string; tokens: number; cost: number; calls: number }[];
  top_users: { id: number; name: string; tokens: number; cost: number; calls: number }[];
  month: { budget: number; per_member_limit: number; days: { date: string; cost: number }[] };
};

function kindColors(p: Palette): string[] {
  return [p.accent, p.sport.running, p.sport.swimming, p.sport.strength, p.sport.walking, p.sport.other];
}

function Ai({ days, attempt, retry }: { days: Days; attempt: number; retry(): void }) {
  const state = useReport<AiReport>("ai", days, attempt);

  const daily = useCallback(
    (p: Palette): ChartOption => {
      if (state.status !== "ready") return {};
      const r = state.data;
      const colors = kindColors(p);
      return {
        ...base(p),
        legend: { top: 0, textStyle: { color: p.muted } },
        grid: { left: 44, right: 44, top: 34, bottom: 24 },
        xAxis: { type: "category", axisLabel: { color: p.muted }, data: r.daily.map((d) => shortDate(d.date)), axisLine: { lineStyle: { color: p.line } } },
        yAxis: [
          { type: "value", splitLine: { lineStyle: { color: p.line } }, axisLabel: { color: p.muted, formatter: (v: number) => compact(v) } },
          { type: "value", splitLine: { show: false }, axisLabel: { color: p.muted, formatter: (v: number) => `$${v}` } },
        ],
        series: [
          ...r.kinds.map((k, i) => ({
            name: KIND_LABELS[k] ?? k,
            type: "bar" as const,
            stack: "tokens",
            data: r.daily.map((d) => d.tokens[k] ?? 0),
            itemStyle: { color: colors[i % colors.length] },
          })),
          {
            name: "עלות",
            type: "line" as const,
            yAxisIndex: 1,
            symbol: "none",
            smooth: true,
            smoothMonotone: "x" as const,
            itemStyle: { color: p.text },
            data: r.daily.map((d) => d.cost),
            lineStyle: { color: p.text, width: 1.5, type: "dashed" as const },
          },
        ],
      };
    },
    [state],
  );

  const month = useCallback(
    (p: Palette): ChartOption => {
      if (state.status !== "ready") return {};
      const m = state.data.month;
      const scale = roundScale(Math.max(m.budget, ...m.days.map((d) => d.cost)));
      return {
        ...base(p),
        grid: { left: 44, right: 16, top: 20, bottom: 24 },
        xAxis: { type: "category", axisLabel: { color: p.muted }, data: m.days.map((d) => shortDate(d.date)), axisLine: { lineStyle: { color: p.line } } },
        yAxis: {
          type: "value",
          ...scale,
          splitLine: { lineStyle: { color: p.line } },
          axisLabel: { color: p.muted, formatter: (v: number) => `$${v}` },
        },
        series: [
          {
            name: "מצטבר",
            type: "line",
            areaStyle: { opacity: 0.15, color: p.accent },
            itemStyle: { color: p.accent },
            lineStyle: { color: p.accent, width: 2 },
            symbol: "none",
            data: m.days.map((d) => d.cost),
            markLine: {
              symbol: "none",
              label: { formatter: "תקציב", color: p.warn, position: "insideStartTop" },
              lineStyle: { color: p.warn, type: "dashed" },
              data: [{ yAxis: m.budget }],
            },
          },
        ],
      };
    },
    [state],
  );

  if (state.status === "loading") return <Loading />;
  if (state.status === "error") return <Failed message={state.message} retry={retry} />;
  const r = state.data;
  const t = r.totals;
  const all = t.input + t.output + t.cache_read + t.cache_write;
  return (
    <div className="admin-grid">
      <Stat icon="zap" tone="var(--sport-swimming)" label={`טוקנים ב־${days} ימים`} value={compact(all)} sub={`${num(t.calls)} קריאות · ${t.users} משתמשים`} />
      <Stat icon="gauge" tone="var(--accent)" label="עלות" value={usd(t.cost)} sub={t.calls ? `${usd(t.cost / t.calls)} לקריאה בממוצע` : undefined} />
      <Stat
        icon="bars"
        tone="var(--sport-cycling)"
        label="פילוג טוקנים"
        value={compact(t.output)}
        unit="פלט"
        sub={`קלט ${compact(t.input)} · קאש ${compact(t.cache_read + t.cache_write)}`}
      />
      <Stat
        icon="check"
        tone="var(--sport-walking)"
        label="פגיעה בקאש"
        value={t.cache_hit === null ? "—" : `${Math.round(t.cache_hit * 100)}%`}
        sub="חלק מהקלט שנקרא מהקאש"
      />
      <Card className="admin-wide" title="טוקנים ועלות ליום" explain="adminTokens">
        <Chart build={daily} height={260} />
      </Card>
      <Card title="החודש מול התקציב" explain="adminBudget" caption={`התקציב הכולל ${usd(r.month.budget)}, ולכל משתמש ${usd(r.month.per_member_limit)}.`}>
        <Chart build={month} height={220} />
      </Card>
      <Card title="לפי סוג שימוש" caption="על מה הולכים הטוקנים.">
        <table className="admin-table compact">
          <tbody>
            {r.by_kind.map((k) => (
              <tr key={k.kind}>
                <td>{KIND_LABELS[k.kind] ?? k.kind}</td>
                <td className="num">{compact(k.tokens)}</td>
                <td className="num">{usd(k.cost)}</td>
                <td className="num muted">{num(k.calls)} קריאות</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
      <Card title="המשתמשים הכי יקרים" caption="עשרת המשתמשים עם העלות הגבוהה ביותר בטווח.">
        <table className="admin-table compact">
          <tbody>
            {r.top_users.map((u) => (
              <tr key={u.id}>
                <td>{u.name}</td>
                <td className="num">{compact(u.tokens)}</td>
                <td className="num">{usd(u.cost)}</td>
                <td className="num muted">{num(u.calls)} קריאות</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
      <Card title="לפי מודל" caption="אילו מודלים נקראו, וכמה עלו.">
        <table className="admin-table compact">
          <tbody>
            {r.by_model.map((m) => (
              <tr key={m.model}>
                <td dir="ltr">{m.model}</td>
                <td className="num">{compact(m.tokens)}</td>
                <td className="num">{usd(m.cost)}</td>
                <td className="num muted">{num(m.calls)} קריאות</td>
              </tr>
            ))}
          </tbody>
        </table>
      </Card>
    </div>
  );
}

// --- activity and load ------------------------------------------------------------

type ActivityReport = {
  heatmap: [number, number, number][];
  daily: { date: string; dau: number; wau: number; mau: number; bot: number; miniapp: number; web: number; watch: number }[];
  queues: Record<string, number | null>;
  garmin: { linked: number; stale: number; errors: number; throttled: boolean | null };
};

const QUEUE_LABELS: Record<string, string> = { celery: "משימות רקע", coach: "תשובות המאמן" };

function Activity({ days, attempt, retry }: { days: Days; attempt: number; retry(): void }) {
  const state = useReport<ActivityReport>("activity", days, attempt);

  const heat = useCallback(
    (p: Palette): ChartOption => {
      if (state.status !== "ready") return {};
      const data = state.data.heatmap.map(([dow, hour, n]) => [hour, dow, n]);
      const max = Math.max(1, ...data.map((d) => d[2]));
      return {
        ...base(p),
        tooltip: {
          ...(base(p).tooltip as object),
          trigger: "item",
          formatter: (x: unknown) => {
            const [hour, dow, n] = (x as { value: number[] }).value;
            return `יום ${WEEKDAYS[dow]}, ${String(hour).padStart(2, "0")}:00<br/>${n} בקשות`;
          },
        },
        grid: { left: 56, right: 12, top: 8, bottom: 62 },
        xAxis: { type: "category", axisLabel: { color: p.muted }, data: Array.from({ length: 24 }, (_, h) => String(h).padStart(2, "0")), splitArea: { show: false }, axisLine: { lineStyle: { color: p.line } } },
        yAxis: { type: "category", axisLabel: { color: p.muted }, data: WEEKDAYS, inverse: true, axisLine: { show: false } },
        visualMap: {
          min: 0,
          max,
          orient: "horizontal",
          left: "center",
          bottom: 0,
          itemWidth: 12,
          itemHeight: 120,
          text: ["עמוס", "רגוע"],
          calculable: false,
          textStyle: { color: p.muted },
          inRange: { color: [p.heatLo, p.accent] },
        },
        series: [{ type: "heatmap", data, itemStyle: { borderColor: p.card, borderWidth: 2, borderRadius: 3 } }],
      };
    },
    [state],
  );

  const users = useCallback(
    (p: Palette): ChartOption => {
      if (state.status !== "ready") return {};
      const d = state.data.daily;
      const line = (name: string, key: "dau" | "wau" | "mau", color: string) => ({
        name, type: "line" as const, symbol: "none", data: d.map((x) => x[key]), lineStyle: { color, width: 2 }, itemStyle: { color },
      });
      return {
        ...base(p),
        legend: { top: 0, textStyle: { color: p.muted } },
        grid: { left: 36, right: 16, top: 34, bottom: 24 },
        xAxis: { type: "category", axisLabel: { color: p.muted }, data: d.map((x) => shortDate(x.date)), axisLine: { lineStyle: { color: p.line } } },
        yAxis: { type: "value", axisLabel: { color: p.muted }, minInterval: 1, splitLine: { lineStyle: { color: p.line } } },
        series: [line("יומי", "dau", p.accent), line("שבועי", "wau", p.sport.running), line("חודשי", "mau", p.sport.swimming)],
      };
    },
    [state],
  );

  const channels = useCallback(
    (p: Palette): ChartOption => {
      if (state.status !== "ready") return {};
      const d = state.data.daily;
      const bar = (key: "bot" | "miniapp" | "web" | "watch", color: string) => ({
        name: CHANNEL_LABELS[key], type: "bar" as const, stack: "c", data: d.map((x) => x[key]), itemStyle: { color },
      });
      return {
        ...base(p),
        legend: { top: 0, textStyle: { color: p.muted } },
        grid: { left: 40, right: 16, top: 34, bottom: 24 },
        xAxis: { type: "category", axisLabel: { color: p.muted }, data: d.map((x) => shortDate(x.date)), axisLine: { lineStyle: { color: p.line } } },
        yAxis: { type: "value", splitLine: { lineStyle: { color: p.line } }, axisLabel: { color: p.muted, formatter: (v: number) => compact(v) } },
        series: [bar("bot", p.sport.swimming), bar("miniapp", p.sport.running), bar("web", p.accent), bar("watch", p.sport.cycling)],
      };
    },
    [state],
  );

  if (state.status === "loading") return <Loading />;
  if (state.status === "error") return <Failed message={state.message} retry={retry} />;
  const r = state.data;
  const today = r.daily[r.daily.length - 1];
  return (
    <div className="admin-grid">
      <Stat icon="pulse" tone="var(--accent)" label="פעילים היום" value={num(today?.dau ?? 0)} sub={`${today?.wau ?? 0} השבוע · ${today?.mau ?? 0} החודש`} />
      <Stat
        icon="watch"
        tone={r.garmin.stale || r.garmin.throttled ? "var(--warn)" : "var(--sport-walking)"}
        label="סנכרון Garmin"
        value={`${r.garmin.linked - r.garmin.stale}/${r.garmin.linked}`}
        sub={[
          r.garmin.stale ? `${r.garmin.stale} לא הסתנכרנו 30 שעות` : "כולם הסתנכרנו",
          r.garmin.errors ? `${r.garmin.errors} עם שגיאה` : null,
          r.garmin.throttled ? "Garmin חוסם כרגע" : null,
        ].filter(Boolean).join(" · ")}
      />
      {Object.entries(r.queues).map(([queue, length]) => (
        <Stat
          key={queue}
          icon="clock"
          tone={length && length > 20 ? "var(--warn)" : "var(--sport-cycling)"}
          label={`תור: ${QUEUE_LABELS[queue] ?? queue}`}
          value={length === null ? "—" : num(length)}
          sub="משימות שמחכות ל־worker עכשיו"
        />
      ))}
      <Card className="admin-wide" title="שעות העומס" explain="adminHeat" caption={`${days} הימים האחרונים, שעון ישראל.`}>
        <Chart build={heat} height={300} />
      </Card>
      <Card title="משתמשים פעילים" explain="adminActive">
        <Chart build={users} height={230} />
      </Card>
      <Card title="מאיפה הבקשות מגיעות" explain="adminChannels">
        <Chart build={channels} height={230} />
      </Card>
    </div>
  );
}

// --- server -----------------------------------------------------------------------

type ServerNow = {
  at: string;
  stale: boolean;
  load1: number;
  cpu_count: number;
  mem_used_pct: number;
  disk_used_pct: number;
  services_up: number;
  services_total: number;
  site_ok: boolean;
  error_lines: number;
  backup_age_h: number | null;
  commit: string | null;
};
type ServerReport = {
  now: ServerNow | null;
  points: ServerPoint[];
};
type ServerPoint = { t: string; load_pct: number; mem: number; disk: number; services_down: number; site_ok: boolean; errors: number; backup_age_h: number | null };

const clock = (iso: string, withDate: boolean) =>
  new Date(iso).toLocaleString("he-IL", withDate ? { day: "numeric", month: "numeric", hour: "2-digit", minute: "2-digit" } : { hour: "2-digit", minute: "2-digit" });

/** The readings on a time axis. A gap in them is broken, not drawn over: the server may have been down. */
function withGaps(points: ServerPoint[], value: (x: ServerPoint) => number, days: Days): [number, number | null][] {
  const longest = (days === 7 ? 25 : 150) * 60_000;
  const out: [number, number | null][] = [];
  points.forEach((x, i) => {
    const t = Date.parse(x.t);
    const before = i ? Date.parse(points[i - 1].t) : t;
    if (t - before > longest) out.push([before + 60_000, null]);
    out.push([t, value(x)]);
  });
  return out;
}

/** What the two server charts share: the same time axis over the whole range, so they line up. */
function timeFrame(p: Palette, days: Days, unit: string) {
  const now = Date.now();
  return {
    legend: { top: 0, textStyle: { color: p.muted } },
    grid: { left: 42, right: 16, top: 34, bottom: 24 },
    xAxis: {
      type: "time" as const, min: now - days * 86_400_000, max: now,
      axisLine: { lineStyle: { color: p.line } }, axisTick: { show: false }, splitLine: { show: false },
      axisLabel: { color: p.muted, hideOverlap: true, alignMinLabel: "left" as const, formatter: (v: number) => { const d = new Date(v); return `${d.getDate()}.${d.getMonth() + 1}`; } },
    },
    tooltip: {
      ...(base(p).tooltip as object),
      formatter: (params: unknown) => {
        const rows = (params as { seriesName: string; marker: string; value: [number, number | null] }[]).filter((x) => x.value[1] !== null && (unit || x.value[1]));
        if (!rows.length) return "";
        return [clock(new Date(rows[0].value[0]).toISOString(), true), ...rows.map((x) => `${x.marker} ${x.seriesName}: <b>${x.value[1]}${unit}</b>`)].join("<br/>");
      },
    },
  };
}

function Server({ days, attempt, retry }: { days: Days; attempt: number; retry(): void }) {
  const state = useReport<ServerReport>("server", days, attempt);
  const usage = useCallback(
    (p: Palette): ChartOption => {
      if (state.status !== "ready") return {};
      const pts = state.data.points;
      const line = (name: string, value: (x: ServerPoint) => number, color: string) => ({
        name, type: "line" as const, data: withGaps(pts, value, days), symbol: "none", lineStyle: { color, width: 2 }, itemStyle: { color },
      });
      return {
        ...base(p),
        ...timeFrame(p, days, "%"),
        yAxis: { type: "value", min: 0, max: 100, axisLabel: { color: p.muted, formatter: "{value}%" }, splitLine: { lineStyle: { color: p.line } } },
        series: [
          line("מעבד", (x) => Math.min(100, x.load_pct), p.sport.running),
          line("זיכרון", (x) => x.mem, p.sport.strength),
          line("דיסק", (x) => x.disk, p.sport.swimming),
        ],
      };
    },
    [state, days],
  );
  const trouble = useCallback(
    (p: Palette): ChartOption => {
      if (state.status !== "ready") return {};
      const pts = state.data.points;
      const bar = (name: string, value: (x: ServerPoint) => number, color: string) => ({
        name, type: "bar" as const, stack: "t", barWidth: 4, itemStyle: { color },
        // Zeros too: bars are stacked by their place in the list, not by their time.
        data: pts.map((x) => [Date.parse(x.t), value(x)]),
      });
      return {
        ...base(p),
        ...timeFrame(p, days, ""),
        yAxis: { type: "value", axisLabel: { color: p.muted }, min: 0, minInterval: 1, splitLine: { lineStyle: { color: p.line } } },
        series: [
          bar("שגיאות בלוגים", (x) => x.errors, p.sport.other),
          bar("שירותים למטה", (x) => x.services_down, p.sport.cycling),
          bar("האתר לא ענה", (x) => (x.site_ok ? 0 : 1), p.sport.strength),
        ],
      };
    },
    [state, days],
  );
  if (state.status === "loading") return <Loading />;
  if (state.status === "error") return <Failed message={state.message} retry={retry} />;
  const n = state.data.now;
  if (!n) return <Card title="אין עדיין מדידות" caption="בדיקת השרת שומרת מדידה כל 10 דקות. המדידה הראשונה תופיע אחרי הריצה הבאה." />;
  const loadPct = Math.round((n.load1 * 100) / Math.max(n.cpu_count, 1));
  const tone = (v: number, warn: number, bad: number) => (v >= bad ? "var(--bad)" : v >= warn ? "var(--warn)" : "var(--good)");
  return (
    <div className="admin-grid">
      <Stat icon="gauge" tone={tone(loadPct, 70, 100)} label="עומס מעבד" value={`${loadPct}%`} sub={`${n.load1} על ${n.cpu_count} ליבות`} />
      <Stat icon="bars" tone={tone(n.mem_used_pct, 80, 92)} label="זיכרון בשימוש" value={`${Math.round(n.mem_used_pct)}%`} />
      <Stat icon="drop" tone={tone(n.disk_used_pct, 85, 90)} label="דיסק בשימוש" value={`${Math.round(n.disk_used_pct)}%`} />
      <Stat
        icon="check"
        tone={n.services_up === n.services_total && n.site_ok ? "var(--good)" : "var(--bad)"}
        label="שירותים"
        value={`${n.services_up}/${n.services_total}`}
        sub={n.site_ok ? "האתר עונה" : "האתר לא עונה"}
      />
      <Stat
        icon="download"
        tone={n.backup_age_h === null || n.backup_age_h >= 26 ? "var(--bad)" : "var(--good)"}
        label="גיבוי אחרון"
        value={n.backup_age_h === null ? "אין" : String(n.backup_age_h)}
        unit={n.backup_age_h === null ? undefined : "שעות"}
        sub="מוצפן, כל לילה ב־03:30"
      />
      <Stat
        icon="clock"
        tone={n.stale ? "var(--bad)" : "var(--muted)"}
        label="מדידה אחרונה"
        value={clock(n.at, false)}
        sub={`${n.stale ? "ישנה: בדיקת השרת לא דיווחה" : `גרסה ${n.commit ?? "—"}\u200f`} · ${n.error_lines} שגיאות ב־10 דק'`}
      />
      <Card className="admin-wide" title="מעבד, זיכרון ודיסק" explain="adminServer" caption={days === 7 ? "מדידה כל 10 דקות." : "ממוצע לכל שעה."}>
        <Chart build={usage} height={260} />
      </Card>
      <Card className="admin-wide" title="תקלות לאורך הזמן" explain="adminTrouble">
        <Chart build={trouble} height={200} />
      </Card>
    </div>
  );
}

// --- issues ------------------------------------------------------------------------

type Incident = {
  id: number;
  source: "app" | "server";
  key: string;
  severity: "critical" | "warning";
  text: string;
  label: string;
  opened_at: string;
  last_seen_at: string;
  resolved_at: string | null;
  acknowledged_at: string | null;
  minutes: number;
};
type IssuesReport = { open: Incident[]; resolved: Incident[]; counts: { resolved: number; median_minutes: number | null } };

function duration(minutes: number): string {
  if (minutes < 60) return `${minutes} דק'`;
  if (minutes < 48 * 60) return `${Math.round(minutes / 6) / 10} שע'`;
  return `${Math.round(minutes / 1440)} ימים`;
}

function Issues({ days, attempt, retry }: { days: Days; attempt: number; retry(): void }) {
  const state = useReport<IssuesReport>("issues", days, attempt);
  const [busy, setBusy] = useState<number | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const acknowledge = async (id: number) => {
    setBusy(id);
    setProblem(null);
    try {
      const { job } = await apiPost<{ job: string }>(`/api/admin/incidents/${id}/ack`);
      await waitForJob(job, 30_000);
      retry();
    } catch (err) {
      if (err instanceof LoggedOutError) window.location.reload();
      else setProblem("לא הצלחתי לסמן. אפשר לנסות שוב.");
    } finally {
      setBusy(null);
    }
  };
  if (state.status === "loading") return <Loading />;
  if (state.status === "error") return <Failed message={state.message} retry={retry} />;
  const r = state.data;
  return (
    <div className="admin-grid">
      <Card
        className="admin-wide"
        title={r.open.length ? `פתוחות (${r.open.length})` : "אין תקלות פתוחות"}
        caption="תקלה קריטית נשלחת לטלפון כשהיא נפתחת, שוב כל 12 שעות עד שמסמנים שראית, וכשהיא נפתרת. אזהרה מחכה כאן."
      >
        {problem && <p className="admin-error" role="alert">{problem}</p>}
        {r.open.length === 0 ? (
          <p className="muted">כל הבדיקות עוברות.</p>
        ) : (
          <ul className="admin-incidents">
            {r.open.map((i) => (
              <li key={i.id} className={i.severity}>
                <div className="admin-incident-head">
                  <span className={`admin-badge ${i.severity === "critical" ? "bad" : "warn"}`}>{i.severity === "critical" ? "קריטי" : "אזהרה"}</span>
                  <strong>{i.label}</strong>
                  <span className="muted small">{i.source === "server" ? "שרת" : "אפליקציה"} · נפתחה {ago(i.opened_at)} · נבדקה {ago(i.last_seen_at)}</span>
                </div>
                <p>{i.text}</p>
                {i.severity === "critical" &&
                  (i.acknowledged_at ? (
                    <span className="muted small">סימנת שראית {ago(i.acknowledged_at)}. לא תגיע תזכורת.</span>
                  ) : (
                    <button className="admin-refresh" disabled={busy === i.id} onClick={() => acknowledge(i.id)}>
                      {busy === i.id ? "מסמן…" : "ראיתי, בלי תזכורות"}
                    </button>
                  ))}
              </li>
            ))}
          </ul>
        )}
      </Card>
      <Card
        className="admin-wide"
        title={`נפתרו (${r.counts.resolved})`}
        caption={r.counts.median_minutes !== null ? `זמן חציוני עד שנפתרה: ${duration(r.counts.median_minutes)}.` : "לא נפתרו תקלות בטווח הזה."}
      >
        {r.resolved.length > 0 && (
          <div className="admin-table-wrap">
            <table className="admin-table compact">
              <thead>
                <tr><th>מה</th><th>פרטים</th><th>נפתחה</th><th>נמשכה</th></tr>
              </thead>
              <tbody>
                {r.resolved.map((i) => (
                  <tr key={i.id}>
                    <td>
                      <span className={`admin-badge ${i.severity === "critical" ? "bad" : "warn"}`}>{i.label}</span>
                    </td>
                    <td className="small">{i.text}</td>
                    <td className="small muted">{clock(i.opened_at, true)}</td>
                    <td className="num">{duration(i.minutes)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  );
}

// --- feedback ---------------------------------------------------------------------

type FeedbackItem = {
  id: number;
  user_id: number;
  name: string;
  channel: string;
  category: string;
  label: string;
  text: string;
  context: string | null;
  created_at: string | null;
  status: "new" | "read" | "done";
  reply: string | null;
  replied_at: string | null;
};
type FeedbackReport = { items: FeedbackItem[]; counts: { new: number; read: number; done: number } };
type StatusFilter = "all" | "new" | "read" | "done";
const STATUS_LABELS: Record<FeedbackItem["status"], string> = { new: "חדש", read: "נקרא", done: "טופל" };
const CONTEXT_LABELS: Record<string, string> = { settings: "מההגדרות", coach: "מהמאמן", chat: "מהשיחה" };

function Feedback({ days, attempt, retry }: { days: Days; attempt: number; retry(): void }) {
  const state = useReport<FeedbackReport>("feedback", days, attempt);
  const [filter, setFilter] = useState<StatusFilter>("all");
  const [notice, setNotice] = useState<string | null>(null);
  if (state.status === "loading") return <Loading />;
  if (state.status === "error") return <Failed message={state.message} retry={retry} />;
  const r = state.data;
  const items = r.items.filter((i) => filter === "all" || i.status === filter);
  const total = r.counts.new + r.counts.read + r.counts.done;
  return (
    <div className="admin-grid">
      <Card className="admin-wide" title={`משוב והצעות (${total})`} caption={`כל מה שעוד פתוח, ומה שטופל מתוך מה שנשלח ב־${days} הימים האחרונים. תשובה מגיעה אליהם בבוט, בהתראות באתר ובטלפון.`}>
        <GlassSegmented<StatusFilter>
          options={[
            { key: "all", label: "הכל" },
            { key: "new", label: `חדש (${r.counts.new})` },
            { key: "read", label: `נקרא (${r.counts.read})` },
            { key: "done", label: `טופל (${r.counts.done})` },
          ]}
          value={filter}
          onChange={setFilter}
          label="סטטוס"
          size="sm"
        />
        {notice && <p className="admin-notice" role="status">{notice}</p>}
        {items.length === 0 ? (
          <p className="muted">{total ? "אין משוב בסטטוס הזה." : "עוד לא התקבל משוב בטווח הזה."}</p>
        ) : (
          <ul className="admin-feedback">
            {items.map((i) => (
              <FeedbackRow key={i.id} item={i} retry={retry} say={setNotice} />
            ))}
          </ul>
        )}
      </Card>
    </div>
  );
}

function FeedbackRow({ item, retry, say }: { item: FeedbackItem; retry(): void; say(text: string | null): void }) {
  const [busy, setBusy] = useState(false);
  const [replying, setReplying] = useState(false);
  const [text, setText] = useState("");
  const run = async (path: string, body: unknown, said: string) => {
    setBusy(true);
    say(null);
    const result = await adminWrite(path, body);
    setBusy(false);
    say(result.ok ? said : (result.message ?? "לא הצליח. אפשר לנסות שוב."));
    if (result.ok) retry();
  };
  return (
    <li className={`is-${item.status}`}>
      <div className="admin-incident-head">
        <span className={`admin-badge ${item.category === "bug" ? "bad" : ""}`}>{item.label}</span>
        <strong>{item.name}</strong>
        <span className="muted small">
          {item.channel === "web" ? "אתר" : "בוט"}
          {item.context && CONTEXT_LABELS[item.context] ? ` · ${CONTEXT_LABELS[item.context]}` : ""} · {ago(item.created_at)}
        </span>
        <span className={`admin-badge ${item.status === "new" ? "warn" : ""}`}>{STATUS_LABELS[item.status]}</span>
      </div>
      <p className="admin-feedback-text">{item.text}</p>
      {item.reply && (
        <div className="admin-feedback-reply">
          <span className="muted small">התשובה שלך · {ago(item.replied_at)}</span>
          <p className="admin-feedback-text">{item.reply}</p>
        </div>
      )}
      {replying ? (
        <div className="admin-reply-box">
          <textarea rows={3} maxLength={2000} value={text} onChange={(e) => setText(e.target.value)} placeholder="התשובה תגיע למשתמש כטקסט רגיל." aria-label="תשובה" />
          <div className="admin-actions">
            <button
              className="admin-button good"
              disabled={busy || !text.trim()}
              onClick={() => run(`/api/admin/feedback/${item.id}/reply`, { text: text.trim() }, `התשובה נשלחה ל${item.name}.`).then(() => setReplying(false))}
            >
              {busy ? "שולח…" : "שליחה"}
            </button>
            <button className="admin-button" disabled={busy} onClick={() => setReplying(false)}>ביטול</button>
          </div>
        </div>
      ) : (
        <div className="admin-actions">
          <button className="admin-button" disabled={busy} onClick={() => setReplying(true)}>{item.reply ? "תשובה נוספת" : "תשובה"}</button>
          {item.status === "new" && (
            <button className="admin-button" disabled={busy} onClick={() => run(`/api/admin/feedback/${item.id}/status`, { status: "read" }, "סומן כנקרא.")}>סמן כנקרא</button>
          )}
          {item.status !== "done" && (
            <button className="admin-button" disabled={busy} onClick={() => run(`/api/admin/feedback/${item.id}/status`, { status: "done" }, "סומן כטופל.")}>סמן כטופל</button>
          )}
          {item.status === "done" && (
            <button className="admin-button" disabled={busy} onClick={() => run(`/api/admin/feedback/${item.id}/status`, { status: "read" }, "הוחזר לנקרא.")}>החזר לפתוח</button>
          )}
        </div>
      )}
    </li>
  );
}

// --- security log -----------------------------------------------------------------

type AuditEvent = {
  id: number;
  at: string | null;
  event: string;
  label: string;
  user_id: number | null;
  name: string | null;
  by: string | null;
  ip: string | null;
  detail: Record<string, unknown> | null;
};
type AuditReport = { events: AuditEvent[]; kinds: { event: string; label: string }[] };
const DETAIL_LABELS: Record<string, string> = { from: "מ־", to: "ל־", default: "ברירת מחדל", member: "משתמש", by: "", channel: "ערוץ" };

function detailText(detail: AuditEvent["detail"]): string {
  if (!detail) return "";
  return Object.entries(detail)
    .filter(([k, v]) => k !== "by" && v !== null && v !== undefined && v !== "")
    .map(([k, v]) => `${DETAIL_LABELS[k] ?? k} ${typeof v === "object" ? JSON.stringify(v) : String(v)}`.trim())
    .join(" · ");
}

function Audit({ days, attempt, retry }: { days: Days; attempt: number; retry(): void }) {
  const state = useReport<AuditReport>("audit", days, attempt);
  const [kind, setKind] = useState("");
  const [query, setQuery] = useState("");
  const rows = useMemo(() => {
    if (state.status !== "ready") return [];
    const q = query.trim().toLowerCase();
    return state.data.events.filter(
      (e) =>
        (!kind || e.event === kind) &&
        (!q || (e.name ?? "").toLowerCase().includes(q) || (e.by ?? "").toLowerCase().includes(q) || (e.ip ?? "").includes(q) || e.label.toLowerCase().includes(q)),
    );
  }, [state, kind, query]);
  if (state.status === "loading") return <Loading />;
  if (state.status === "error") return <Failed message={state.message} retry={retry} />;
  return (
    <div className="admin-grid">
      <Card className="admin-wide" title={`יומן אבטחה (${rows.length})`} caption={`כניסות, סיסמאות, חיבורים, מחיקות ופעולות המנהל - ב־${days} הימים האחרונים (עד 500 האחרונים).`}>
        <div className="admin-filters">
          <select className="admin-select" value={kind} onChange={(e) => setKind(e.target.value)} aria-label="סוג אירוע">
            <option value="">כל האירועים</option>
            {state.data.kinds.map((k) => (
              <option key={k.event} value={k.event}>{k.label}</option>
            ))}
          </select>
          <input className="admin-search" type="search" placeholder="חיפוש לפי שם או כתובת IP" value={query} onChange={(e) => setQuery(e.target.value)} />
        </div>
        {rows.length === 0 ? (
          <p className="muted">אין אירועים שמתאימים.</p>
        ) : (
          <div className="admin-table-wrap">
            <table className="admin-table compact">
              <thead>
                <tr><th>מתי</th><th>מה</th><th>משתמש</th><th>על ידי</th><th>IP</th><th>פרטים</th></tr>
              </thead>
              <tbody>
                {rows.map((e) => (
                  <tr key={e.id}>
                    <td className="small muted">{e.at ? clock(e.at, true) : ""}</td>
                    <td>{e.label}</td>
                    <td>{e.name ?? <span className="muted">—</span>}</td>
                    <td>{e.by ?? <span className="muted">—</span>}</td>
                    <td className="small" dir="ltr">{e.ip ?? ""}</td>
                    <td className="small">{detailText(e.detail)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Card>
    </div>
  );
}
