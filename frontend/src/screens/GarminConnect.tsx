/**
 * The website's "connect Garmin": what a member sees until their account
 * has a Garmin connection - after signing up, or when the connection
 * expired. Garmin's password goes to our server only to log in to Garmin
 * and is never stored; Telegram stays one click away for those who prefer it.
 */

import { useState, type FormEvent } from "react";
import { ApiError, LoggedOutError, connectGarmin, waitForGarmin } from "../api";
import { Icon } from "../components/icons";
import "./webauth.css";

const HOURS = Array.from({ length: 18 }, (_, i) => i + 6); // 06:00-23:00

export function GarminConnect({
  name,
  onConnected,
  onLoggedOut,
  onTelegram,
}: {
  name: string;
  onConnected(): void;
  onLoggedOut(): void;
  onTelegram(): void;
}) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [hour, setHour] = useState("21");
  const [stage, setStage] = useState<"form" | "connecting" | "waiting" | "slow">("form");
  const [error, setError] = useState<string | null>(null);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (stage !== "form") return;
    setError(null);
    setStage("connecting");
    try {
      await connectGarmin(email.trim(), password, hour === "" ? null : Number(hour));
    } catch (err) {
      if (err instanceof LoggedOutError) return onLoggedOut();
      setError(err instanceof ApiError ? err.message : "אין חיבור לשרת. אפשר לנסות שוב.");
      setStage("form");
      return;
    }
    setPassword(""); // not kept in the page a moment longer than needed
    setStage("waiting");
    if (await waitForGarmin()) onConnected();
    else setStage("slow");
  };

  if (stage === "waiting" || stage === "slow") {
    return (
      <main className="auth-page">
        <div className="brand" aria-label="Garmin Assistant"><b>Garmin</b><span>Assistant</span></div>
        <section className="card auth-card">
          <h1>{stage === "waiting" ? "Garmin מחובר" : "החיבור נקלט"}</h1>
          <p className="auth-text">
            {stage === "waiting"
              ? "מכין את החשבון ומושך את הנתונים מגרמין…"
              : "זה לוקח קצת יותר מהרגיל. הנתונים יופיעו בעוד כמה דקות."}
          </p>
          {stage === "slow" && (
            <button className="auth-primary" onClick={onConnected}>להמשיך</button>
          )}
        </section>
      </main>
    );
  }

  const busy = stage === "connecting";
  return (
    <main className="auth-page">
      <div className="brand" aria-label="Garmin Assistant"><b>Garmin</b><span>Assistant</span></div>
      <section className="card auth-card">
        <h1>{`שלום ${name}`.trim()}</h1>
        <p className="auth-text auth-lead">נשאר רק לחבר את חשבון Garmin Connect שלך, כדי שהנתונים מהשעון יגיעו לכאן.</p>
        <form onSubmit={submit} className="auth-form">
          <label className="auth-field">
            <span>המייל של Garmin Connect</span>
            <input type="email" dir="ltr" autoComplete="username" required maxLength={254}
              value={email} onChange={(e) => setEmail(e.target.value)} disabled={busy} />
          </label>
          <label className="auth-field">
            <span>הסיסמה של Garmin Connect</span>
            <input type="password" dir="ltr" autoComplete="current-password" required maxLength={200}
              value={password} onChange={(e) => setPassword(e.target.value)} disabled={busy} />
          </label>
          <label className="auth-field">
            <span>סיכום יומי מהמאמן</span>
            <select value={hour} onChange={(e) => setHour(e.target.value)} disabled={busy}>
              {HOURS.map((h) => (
                <option key={h} value={String(h)}>{`בשעה ${String(h).padStart(2, "0")}:00`}</option>
              ))}
              <option value="">בלי סיכום יומי</option>
            </select>
          </label>
          {error && <p className="auth-error" role="alert">{error}</p>}
          <button className="auth-primary" disabled={busy}>
            {busy ? "החיבור מתבצע… עד דקה" : "חיבור Garmin"}
          </button>
        </form>
        <p className="auth-note">
          <Icon name="lock" size={15} /> הסיסמה נשלחת ישירות לגרמין ולא נשמרת אצלנו. נשמר רק מפתח גישה מוצפן, ואפשר לנתק אותו בכל רגע.
          חשבונות Garmin עם אימות דו שלבי עדיין לא נתמכים.
        </p>
        <div className="auth-links">
          <button type="button" onClick={onTelegram}>חיבור דרך הבוט בטלגרם</button>
        </div>
      </section>
    </main>
  );
}
