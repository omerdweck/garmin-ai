import { useState } from "react";

import { Icon } from "./icons";
import { apiPost, LoggedOutError, waitForJob } from "../api";
import { failureText } from "../errors";

/*
 * "משוב והצעות": a bug or an idea for the owner. The worker stores it and
 * tells the owner's phone (routers/feedback.py); the answer comes back to the
 * notifications screen, and to Telegram for those who have it.
 */

type Category = "bug" | "idea" | "other";
const CATEGORIES: { key: Category; label: string }[] = [
  { key: "bug", label: "באג" },
  { key: "idea", label: "רעיון" },
  { key: "other", label: "אחר" },
];
const MAX = 2000;

export function FeedbackForm({ context, onLoggedOut }: { context: string; onLoggedOut(): void }) {
  const [category, setCategory] = useState<Category>("idea");
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState<{ ok: boolean; message: string } | null>(null);

  const send = async () => {
    setBusy(true);
    setResult(null);
    try {
      const { job } = await apiPost<{ job: string }>("/api/feedback", { category, text: text.trim(), context });
      const done = await waitForJob(job, 30_000);
      if (done.ok) {
        setText("");
        setResult({ ok: true, message: "תודה! ההודעה נשלחה. כשתהיה תשובה, היא תופיע בהתראות." });
      } else {
        setResult({ ok: false, message: done.message ?? "לא נשלח. אפשר לנסות שוב." });
      }
    } catch (err) {
      if (err instanceof LoggedOutError) onLoggedOut();
      else setResult({ ok: false, message: failureText(err, "לא נשלח. כדאי לבדוק את החיבור ולנסות שוב.") });
    } finally {
      setBusy(false);
    }
  };

  return (
    <section className="card settings-card feedback-form">
      <h2 className="ct"><Icon name="bulb" size={20} />משוב והצעות</h2>
      <p className="auth-text">מצאת באג? יש לך רעיון לשיפור? מה שנכתב כאן מגיע ישירות למפתח.</p>
      <div className="feedback-kinds" role="radiogroup" aria-label="סוג">
        {CATEGORIES.map((c) => (
          <button
            key={c.key}
            type="button"
            role="radio"
            aria-checked={category === c.key}
            className={category === c.key ? "on" : ""}
            onClick={() => setCategory(c.key)}
          >
            {c.label}
          </button>
        ))}
      </div>
      <label className="auth-field">
        ההודעה
        <textarea
          rows={4}
          maxLength={MAX}
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder={category === "bug" ? "מה קרה, ואיפה?" : "מה היית רוצה שיהיה?"}
        />
        <small>
          {text.length}/{MAX}
        </small>
      </label>
      {result && (
        <p className={result.ok ? "auth-text" : "auth-error"} role="status">
          {result.message}
        </p>
      )}
      <button className="auth-primary" disabled={busy || !text.trim()} onClick={send}>
        {busy ? "שולח…" : "שליחה"}
      </button>
    </section>
  );
}
