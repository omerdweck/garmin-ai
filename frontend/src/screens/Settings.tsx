/**
 * The website's settings: when the summaries come, which unprompted coach
 * messages are on, what the coach remembers, pausing Garmin and deleting the
 * account. The same choices the bot offers under ⚙️, stored on the same row,
 * so a change here is a change in Telegram too.
 *
 * Preferences save on change. Everything that touches more than a preference
 * runs in the worker and is waited on like a chat job.
 */

import { useEffect, useState } from "react";
import {
  ApiError,
  LoggedOutError,
  settingsApi,
  waitForJob,
  type CoachProfile,
  type Settings as SettingsData,
  type SettingsAction,
} from "../api";
import { FeedbackForm } from "../components/FeedbackForm";
import { addPasskey, listPasskeys, passkeysSupported, removePasskey, type PasskeyRow } from "../passkeys";
import "./settings.css";
import "./webauth.css";

const DAYS = ["ראשון", "שני", "שלישי", "רביעי", "חמישי", "שישי", "שבת"];
const HOURS = Array.from({ length: 18 }, (_, i) => i + 6); // 06:00-23:00
// Sleep targets in half hours, 6:00-9:00 - the same choices as the bot.
const SLEEP_TARGETS = Array.from({ length: 7 }, (_, i) => 360 + i * 30);

function sleepLabel(minutes: number) {
  return `${Math.floor(minutes / 60)}:${String(minutes % 60).padStart(2, "0")} שעות`;
}

const FIELD_LABELS: Record<string, string> = {
  sports: "ענפים",
  experience: "ניסיון",
  training_days: "ימים פנויים לאימון",
  max_session_minutes: "אורך אימון מקסימלי (דק')",
  equipment: "ציוד",
  pool_length_m: "אורך בריכה (מ')",
  ftp_watts: "FTP (וואט)",
  limitations: "מגבלות",
};
const VALUE_LABELS: Record<string, string> = {
  running: "ריצה", cycling: "אופניים", swimming: "שחייה", strength: "כוח", walking: "הליכה",
  hiking: "טיול רגלי", hiit: "HIIT", yoga: "יוגה", mobility: "מוביליטי", other: "אחר",
  beginner: "מתחיל", intermediate: "בינוני", advanced: "מתקדם",
  sun: "ראשון", mon: "שני", tue: "שלישי", wed: "רביעי", thu: "חמישי", fri: "שישי", sat: "שבת",
};

function show(value: unknown): string {
  if (Array.isArray(value)) return value.map((v) => VALUE_LABELS[String(v)] ?? String(v)).join(", ");
  return VALUE_LABELS[String(value)] ?? String(value);
}

function hourLabel(h: number) {
  return `${String(h).padStart(2, "0")}:00`;
}

export function Settings({ onLoggedOut, onDeleted }: { onLoggedOut(): void; onDeleted(): void }) {
  const [data, setData] = useState<SettingsData | null>(null);
  const [profile, setProfile] = useState<CoachProfile | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const fail = (err: unknown) => {
    if (err instanceof LoggedOutError) return onLoggedOut();
    setNotice("לא הצלחתי לשמור. בדוק את החיבור ונסה שוב.");
  };

  useEffect(() => {
    settingsApi.get().then(setData).catch(fail);
    settingsApi.profile().then(setProfile).catch(fail);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const save = async (changes: Partial<SettingsData>) => {
    setNotice(null);
    try {
      setData(await settingsApi.save(changes));
      setNotice("✅ נשמר");
    } catch (err) {
      fail(err);
    }
  };

  const act = async (action: SettingsAction, noteId?: number) => {
    if (busy) return;
    setBusy(true);
    setNotice(null);
    try {
      const { job } = await settingsApi.act(action, noteId);
      const result = await waitForJob(job, 60_000);
      setNotice(result.message ?? null);
      if (action === "delete_note" || action === "clear_notes") setProfile(await settingsApi.profile());
      else setData(await settingsApi.get());
    } catch (err) {
      fail(err);
    } finally {
      setBusy(false);
    }
  };

  if (!data) return <div className="skeleton" style={{ height: 420, margin: 16 }} />;

  const weeklyOn = data.weekly_summary_day !== null && data.weekly_summary_hour !== null;

  return (
    <main className="app settings-page">
      <header className="settings-header">
        <h1 className="page-title">הגדרות</h1>
        <p className="page-subtitle">השינויים כאן חלים גם בבוט בטלגרם</p>
      </header>
      {notice && <p className="settings-notice" role="status">{notice}</p>}

      <section className="card settings-card">
        <h2>🔔 סיכומים</h2>
        <label className="auth-field">
          סיכום יומי
          <select
            value={data.daily_summary_hour ?? ""}
            onChange={(e) => save({ daily_summary_hour: e.target.value === "" ? null : Number(e.target.value) })}
          >
            <option value="">כבוי</option>
            {HOURS.map((h) => <option key={h} value={h}>{hourLabel(h)}</option>)}
          </select>
        </label>
        <div className="settings-row">
          <label className="auth-field">
            סיכום שבועי
            <select
              value={weeklyOn ? String(data.weekly_summary_day) : ""}
              onChange={(e) =>
                save(
                  e.target.value === ""
                    ? { weekly_summary_day: null, weekly_summary_hour: null }
                    : { weekly_summary_day: Number(e.target.value), weekly_summary_hour: data.weekly_summary_hour ?? 20 },
                )
              }
            >
              <option value="">כבוי</option>
              {DAYS.map((d, i) => <option key={d} value={i}>יום {d}</option>)}
            </select>
          </label>
          {weeklyOn && (
            <label className="auth-field">
              שעה
              <select
                value={String(data.weekly_summary_hour)}
                onChange={(e) => save({ weekly_summary_day: data.weekly_summary_day, weekly_summary_hour: Number(e.target.value) })}
              >
                {HOURS.map((h) => <option key={h} value={h}>{hourLabel(h)}</option>)}
              </select>
            </label>
          )}
        </div>
      </section>

      <section className="card settings-card">
        <h2>😴 שינה</h2>
        <label className="auth-field">
          יעד שינה ללילה
          <select
            value={data.sleep_target_minutes}
            onChange={(e) => save({ sleep_target_minutes: Number(e.target.value) })}
          >
            {SLEEP_TARGETS.map((m) => <option key={m} value={m}>{sleepLabel(m)}</option>)}
          </select>
        </label>
        <p className="settings-hint">חוב השינה בכרטיס המוכנות נמדד מול היעד הזה.</p>
      </section>

      <section className="card settings-card">
        <h2>📣 הודעות מהמאמן</h2>
        <label className="auth-check">
          <input
            type="checkbox"
            checked={data.notify_post_workout}
            onChange={(e) => save({ notify_post_workout: e.target.checked })}
          />
          <span>הודעה אחרי כל אימון: סיכום קצר וניתוח</span>
        </label>
        <label className="auth-check">
          <input
            type="checkbox"
            checked={data.notify_anomalies}
            onChange={(e) => save({ notify_anomalies: e.target.checked })}
          />
          <span>התראה כשמדד חורג מהרגיל שלך, לכל היותר פעם ביום</span>
        </label>
      </section>

      <section className="card settings-card">
        <h2>👤 מה המאמן יודע עליך</h2>
        {!profile ? (
          <p className="auth-text">טוען…</p>
        ) : (
          <>
            {Object.keys(profile.profile).length === 0 ? (
              <p className="auth-text">עוד לא נשמר פרופיל. ספר למאמן בשיחה על הימים, הציוד והמטרות שלך.</p>
            ) : (
              <ul className="settings-facts">
                {Object.entries(profile.profile).map(([k, v]) => (
                  <li key={k}><b>{FIELD_LABELS[k] ?? k}:</b> {show(v)}</li>
                ))}
              </ul>
            )}
            {profile.notes.length > 0 && (
              <>
                <h3>📝 דברים שהמאמן זוכר</h3>
                <ul className="settings-notes">
                  {profile.notes.map((n) => (
                    <li key={n.id}>
                      <span>{n.text}</span>
                      <button aria-label="מחק את הזיכרון הזה" disabled={busy} onClick={() => act("delete_note", n.id)}>🗑</button>
                    </li>
                  ))}
                </ul>
                <button
                  className="settings-secondary"
                  disabled={busy}
                  onClick={() => window.confirm("למחוק את כל הזיכרונות של המאמן?") && act("clear_notes")}
                >
                  🧹 מחק את כל הזיכרונות
                </button>
              </>
            )}
            <p className="auth-note">לשינוי פרטים, פשוט ספר למאמן בשיחה.</p>
          </>
        )}
      </section>

      <section className="card settings-card">
        <h2>⌚ Garmin</h2>
        {data.garmin.paused ? (
          <>
            <p className="auth-text">הסנכרון מושהה. כל הנתונים נשמרו.</p>
            <button className="auth-primary" disabled={busy} onClick={() => act("resume_garmin")}>✅ חזור לפעולה</button>
          </>
        ) : (
          <>
            <p className="auth-text">
              מחובר.
              {data.garmin.last_sync_at && ` סנכרון אחרון: ${new Date(data.garmin.last_sync_at).toLocaleString("he-IL", { dateStyle: "short", timeStyle: "short" })}`}
            </p>
            <button
              className="settings-secondary"
              disabled={busy}
              onClick={() => window.confirm("לעצור את הסנכרון והסיכומים? הנתונים נשמרים, וחזרה היא לחיצה אחת.") && act("pause_garmin")}
            >
              🔌 עצור סנכרון
            </button>
          </>
        )}
      </section>

      <FeedbackForm context="settings" onLoggedOut={onLoggedOut} />

      {data.email !== null && passkeysSupported() && <Passkeys onLoggedOut={onLoggedOut} />}

      <DeleteAccount hasPassword={data.email !== null} onLoggedOut={onLoggedOut} onDeleted={onDeleted} />
    </main>
  );
}

function DeleteAccount({ hasPassword, onLoggedOut, onDeleted }: { hasPassword: boolean; onLoggedOut(): void; onDeleted(): void }) {
  const [open, setOpen] = useState(false);
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async () => {
    setError(null);
    setBusy(true);
    try {
      const { job } = await settingsApi.deleteAccount(password, confirm);
      setPassword("");
      const result = await waitForJob(job, 60_000);
      if (result.ok) return onDeleted();
      setError(result.message ?? "לא הצלחתי למחוק. נסה שוב.");
    } catch (err) {
      if (err instanceof LoggedOutError) return onLoggedOut();
      setError(err instanceof ApiError ? err.message : "אין חיבור לשרת. נסה שוב.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="card settings-card settings-danger">
      <h2>⚠️ מחיקת החשבון</h2>
      {!open ? (
        <button className="settings-secondary danger" onClick={() => setOpen(true)}>מחיקת החשבון…</button>
      ) : (
        <>
          <p className="auth-text">
            הפעולה מוחקת לצמיתות את כל נתוני הבריאות והאימונים, את השיחות עם המאמן, את החיבור לגרמין ואת ההגדרות,
            גם בבוט בטלגרם. <b>אי אפשר לשחזר.</b>
          </p>
          {hasPassword && (
            <label className="auth-field">
              הסיסמה שלך באתר
              <input type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
            </label>
          )}
          <label className="auth-field">
            כדי לאשר, הקלד: מחק
            <input value={confirm} onChange={(e) => setConfirm(e.target.value)} />
          </label>
          {error && <p className="auth-error" role="alert">{error}</p>}
          <div className="settings-row">
            <button className="auth-primary danger" disabled={busy || confirm.trim() !== "מחק"} onClick={submit}>
              {busy ? "מוחק…" : "🗑 מחק הכל"}
            </button>
            <button className="settings-secondary" disabled={busy} onClick={() => setOpen(false)}>ביטול</button>
          </div>
        </>
      )}
    </section>
  );
}

/** Face ID / fingerprint for the website: add this device, see and remove the others. */
function Passkeys({ onLoggedOut }: { onLoggedOut(): void }) {
  const [rows, setRows] = useState<PasskeyRow[] | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<{ text: string; bad: boolean } | null>(null);
  const [confirming, setConfirming] = useState<number | null>(null);

  const load = () =>
    listPasskeys()
      .then(setRows)
      .catch((err) => (err instanceof LoggedOutError ? onLoggedOut() : setRows([])));

  useEffect(() => {
    load();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const run = async (action: () => Promise<unknown>, done: string) => {
    setBusy(true);
    setNotice(null);
    try {
      await action();
      setNotice({ text: done, bad: false });
      setConfirming(null);
      await load();
    } catch (err) {
      if (err instanceof LoggedOutError) return onLoggedOut();
      setNotice({ text: err instanceof ApiError ? err.message : "משהו השתבש. נסה שוב.", bad: true });
    } finally {
      setBusy(false);
    }
  };

  const day = (iso: string) => new Date(iso).toLocaleDateString("he-IL", { dateStyle: "short" });

  return (
    <section className="card settings-card">
      <h2>🔑 כניסה עם Face ID או טביעת אצבע</h2>
      <p className="auth-text">
        אחרי שמוסיפים את המכשיר, נכנסים לאתר בלי להקליד סיסמה. הסיסמה ממשיכה לעבוד כרגיל.
      </p>
      {rows && rows.length > 0 && (
        <ul className="passkey-list">
          {rows.map((p) => (
            <li key={p.id}>
              <span>
                <strong>{p.name}</strong>
                <small>
                  נוסף {day(p.created_at)}
                  {p.last_used_at && ` · שימוש אחרון ${day(p.last_used_at)}`}
                </small>
              </span>
              {confirming === p.id ? (
                <span className="passkey-confirm">
                  <button className="settings-secondary danger" disabled={busy} onClick={() => run(() => removePasskey(p.id), "מפתח הגישה נמחק.")}>
                    מחק
                  </button>
                  <button className="settings-secondary" disabled={busy} onClick={() => setConfirming(null)}>
                    ביטול
                  </button>
                </span>
              ) : (
                <button className="settings-secondary" disabled={busy} onClick={() => setConfirming(p.id)}>
                  🗑
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      <button className="settings-secondary" disabled={busy} onClick={() => run(addPasskey, "נוסף. בפעם הבאה אפשר להיכנס בלי סיסמה.")}>
        ➕ הוסף את המכשיר הזה
      </button>
      {notice && <p className={notice.bad ? "auth-error" : "auth-note"}>{notice.text}</p>}
    </section>
  );
}
