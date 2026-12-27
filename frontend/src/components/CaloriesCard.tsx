import { useState } from "react";
import { planner, type CalorieDay, type PlannerAction } from "../api";
import { refreshAll, useApi } from "../hooks/useApi";
import { wholeNumber } from "../errors";
import { g } from "../gender";
import { Icon } from "./icons";
import { Card } from "./ui";
import "./planner.css";

const QUICK = [200, 400, 600, 800];
const REMINDER_HOURS = [9, 13, 17, 20, 22];
const fmt = (n: number) => n.toLocaleString("he-IL");

/**
 * Calorie tracking - the bot's calories screen. Today's meals against the daily
 * target, and against the burn from the watch (or one typed in) when there is
 * one. Off until a daily target is set.
 */
export function CaloriesCard() {
  const { data, error } = useApi<CalorieDay>("/api/calories");
  const [notice, setNotice] = useState<{ text: string; bad: boolean } | null>(null);
  const [busy, setBusy] = useState(false);

  const run = async (action: PlannerAction, params: Record<string, unknown> = {}) => {
    setBusy(true);
    const result = await planner(action, params);
    setBusy(false);
    setNotice({ text: result.message ?? "", bad: !result.ok });
    if (result.ok) void refreshAll();
    return result.ok;
  };

  /** A number the member typed. Not a number: said here, never sent - an empty target means "stop tracking". */
  const runTyped: RunTyped = async (action, typed) => {
    const calories = wholeNumber(typed);
    if (calories !== null) return run(action, { calories });
    setNotice({ text: "צריך להקליד מספר שלם, למשל 500.", bad: true });
    return false;
  };

  // The screen above already says that loading failed.
  if (!data && error) return null;
  if (!data) return <div className="skeleton" style={{ height: 180, borderRadius: 22 }} />;

  return (
    <Card id="today-calories" title="קלוריות" icon="food" className="cal-card">
      {notice && <p className={`pl-notice${notice.bad ? " bad" : ""}`} role="status" style={{ marginBottom: 10 }}>{notice.text}</p>}
      {data.tracking ? <Tracking data={data} busy={busy} run={run} runTyped={runTyped} /> : <Start busy={busy} runTyped={runTyped} />}
    </Card>
  );
}

type Run = (action: PlannerAction, params?: Record<string, unknown>) => Promise<boolean>;
type RunTyped = (action: PlannerAction, typed: string) => Promise<boolean>;

function Start({ busy, runTyped }: { busy: boolean; runTyped: RunTyped }) {
  const [target, setTarget] = useState("2000");
  return (
    <div className="pl-form">
      <p className="cal-line">המעקב כבוי. כדי להתחיל, {g("קבע", "קבעי", "צריך לקבוע")} יעד יומי. אפשר לכבות בכל רגע, ומה שרשמת נשמר.</p>
      <label>
        יעד יומי (קלוריות)
        <span className="pl-inline">
          <input className="pl-input" inputMode="numeric" value={target} onChange={(e) => setTarget(e.target.value)} />
          <button className="pl-btn primary" disabled={busy} onClick={() => runTyped("cal_target", target)}>התחלה</button>
        </span>
      </label>
    </div>
  );
}

function Tracking({ data, busy, run, runTyped }: { data: Extract<CalorieDay, { tracking: true }>; busy: boolean; run: Run; runTyped: RunTyped }) {
  const [meal, setMeal] = useState("");
  const [burn, setBurn] = useState("");
  const [settings, setSettings] = useState(false);
  const [deleting, setDeleting] = useState<number | null>(null);

  const remaining = data.target - data.consumed;
  const pct = Math.min(100, Math.round((data.consumed / data.target) * 100));
  const balance = data.burned != null ? data.consumed - data.burned : null;

  const addMeal = async (calories: number) => {
    if (await run("cal_add", { calories })) setMeal("");
  };

  return (
    <div className="cal-body">
      <div className={`cal-bar${remaining < 0 ? " over" : ""}`} role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}>
        <div style={{ width: `${pct}%` }} />
      </div>
      <div className="cal-numbers">
        <div><b className="num">{fmt(data.consumed)}</b><span>נצרך</span></div>
        <div><b className="num">{fmt(data.target)}</b><span>יעד</span></div>
        <div><b className="num">{data.burned != null ? fmt(data.burned) : "—"}</b><span>נשרף{data.burn_source === "manual" ? " (ידני)" : ""}</span></div>
      </div>
      <p className="cal-line">
        {remaining > 0 ? `נותרו ${fmt(remaining)} ליעד.` : remaining < 0 ? `היעד נחצה ב־${fmt(-remaining)}.` : "בדיוק ביעד."}
        {balance != null && (balance < 0 ? ` גירעון של ${fmt(-balance)}.` : balance > 0 ? ` עודף של ${fmt(balance)}.` : " מאוזן.")}
      </p>
      {data.burn_provisional && <p className="cal-line muted">השריפה עדיין מצטברת. המאזן הסופי ייקבע בסוף היום.</p>}
      {data.burned == null && <p className="cal-line muted">אין עדיין נתון שריפה להיום, אז אין מאזן. אפשר להזין אותו למטה.</p>}

      <div className="pl-section">
        <h3>הוספת ארוחה</h3>
        <span className="pl-chips">
          {QUICK.map((c) => (
            <button key={c} className="pl-btn small" disabled={busy} onClick={() => addMeal(c)}>{fmt(c)}</button>
          ))}
        </span>
        <span className="pl-inline">
          <input className="pl-input" inputMode="numeric" aria-label="קלוריות" placeholder="מספר אחר" value={meal} onChange={(e) => setMeal(e.target.value)} />
          <button className="pl-btn primary" disabled={busy || !meal.trim()} onClick={() => runTyped("cal_add", meal).then((ok) => ok && setMeal(""))}>הוספה</button>
        </span>
      </div>

      {data.entries.length > 0 && (
        <div className="pl-section">
          <h3>היום</h3>
          <ul className="pl-list">
            {data.entries.map((e) => (
              <li key={e.id}>
                <span><b className="num">{fmt(e.calories)}</b> · {e.at}</span>
                {deleting === e.id ? (
                  <span className="pl-inline">
                    <button className="pl-btn small danger" disabled={busy} onClick={() => run("cal_delete", { entry_id: e.id }).then(() => setDeleting(null))}>מחיקה</button>
                    <button className="pl-btn small" disabled={busy} onClick={() => setDeleting(null)}>ביטול</button>
                  </span>
                ) : (
                  <button className="icon-only" aria-label="מחיקת הרישום" disabled={busy} onClick={() => setDeleting(e.id)}><Icon name="trash" size={18} /></button>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}

      <div className="pl-section">
        <h3>שריפה של היום</h3>
        <span className="pl-inline">
          <input className="pl-input" inputMode="numeric" aria-label="שריפה" placeholder="להזין מספר" value={burn} onChange={(e) => setBurn(e.target.value)} />
          <button className="pl-btn" disabled={busy || !burn.trim()} onClick={() => runTyped("cal_burn", burn).then((ok) => ok && setBurn(""))}>שמירה</button>
        </span>
        {data.weekly_average != null && (
          <button className="pl-btn small" style={{ alignSelf: "flex-start" }} disabled={busy} onClick={() => run("cal_burn_average")}>
            לפי ממוצע השבוע ({fmt(data.weekly_average)})
          </button>
        )}
      </div>

      <div className="pl-section">
        <button className="pl-btn small" style={{ alignSelf: "flex-start" }} onClick={() => setSettings(!settings)} aria-expanded={settings}>
          <Icon name="gear" size={16} />הגדרות מעקב
        </button>
        {settings && <TrackingSettings data={data} busy={busy} run={run} runTyped={runTyped} />}
      </div>
    </div>
  );
}

function TrackingSettings({ data, busy, run, runTyped }: { data: Extract<CalorieDay, { tracking: true }>; busy: boolean; run: Run; runTyped: RunTyped }) {
  const [target, setTarget] = useState(String(data.target));
  const [stopping, setStopping] = useState(false);
  const toggle = (h: number) => {
    const hours = data.reminders.includes(h) ? data.reminders.filter((x) => x !== h) : [...data.reminders, h];
    if (hours.length <= 3) void run("cal_reminders", { hours });
  };
  return (
    <div className="pl-form">
      <label>
        יעד יומי
        <span className="pl-inline">
          <input className="pl-input" inputMode="numeric" value={target} onChange={(e) => setTarget(e.target.value)} />
          <button className="pl-btn" disabled={busy} onClick={() => runTyped("cal_target", target)}>שמירה</button>
        </span>
      </label>
      <div className="pl-field" role="group" aria-label="תזכורות">
        <span>תזכורות (עד 3)</span>
        <span className="pl-chips">
          {[...new Set([...REMINDER_HOURS, ...data.reminders])].sort((a, b) => a - b).map((h) => (
            <button key={h} className={`pl-btn small${data.reminders.includes(h) ? " selected" : ""}`} disabled={busy} onClick={() => toggle(h)}>
              {String(h).padStart(2, "0")}:00
            </button>
          ))}
        </span>
      </div>
      {stopping ? (
        <span className="pl-inline">
          <button className="pl-btn danger" disabled={busy} onClick={() => run("cal_target", { calories: null })}>כן, לכבות</button>
          <button className="pl-btn" disabled={busy} onClick={() => setStopping(false)}>ביטול</button>
        </span>
      ) : (
        <button className="pl-btn danger" style={{ alignSelf: "flex-start" }} onClick={() => setStopping(true)}>כיבוי המעקב</button>
      )}
    </div>
  );
}
