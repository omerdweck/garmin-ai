/**
 * The iPhone lock screen widget. iOS lets only installed apps draw there, so
 * the member runs a small script in Scriptable (free). This card makes the
 * script with a read-only key inside, and cancels that key.
 */

import { useEffect, useState } from "react";
import { ApiError, LoggedOutError, widgetApi, type WidgetKeyStatus } from "../api";
import { widgetScript } from "../widget/script";
import { Icon } from "./icons";

const SCRIPTABLE = "https://apps.apple.com/app/scriptable/id1405459188";
const when = (iso: string) => new Date(iso).toLocaleString("he-IL", { dateStyle: "short", timeStyle: "short" });

export function WidgetCard({ onLoggedOut }: { onLoggedOut(): void }) {
  const [status, setStatus] = useState<WidgetKeyStatus | null>(null);
  const [script, setScript] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState<{ text: string; bad: boolean } | null>(null);

  useEffect(() => {
    widgetApi.status().then(setStatus).catch((err) => err instanceof LoggedOutError && onLoggedOut());
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const run = async (action: () => Promise<void>) => {
    setBusy(true);
    setNotice(null);
    try {
      await action();
    } catch (err) {
      if (err instanceof LoggedOutError) return onLoggedOut();
      setNotice({ text: err instanceof ApiError ? err.message : "אין חיבור לשרת. אפשר לנסות שוב.", bad: true });
    } finally {
      setBusy(false);
    }
  };

  const create = () => {
    if (status?.active && !window.confirm("הסקריפט הקודם יפסיק לעבוד. ליצור חדש?")) return;
    run(async () => {
      const { key } = await widgetApi.create();
      setScript(widgetScript(window.location.origin, key));
      setStatus({ active: true, last_used_at: null });
    });
  };

  const revoke = () => {
    if (!window.confirm("לנתק את הווידג'ט? הוא יפסיק להציג נתונים.")) return;
    run(async () => {
      setStatus(await widgetApi.revoke());
      setScript(null);
      setNotice({ text: "הווידג'ט נותק.", bad: false });
    });
  };

  // Its own tap: Safari allows copying only straight from one, not after a request.
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(script!);
      setNotice({ text: "הועתק. עכשיו מדביקים ב־Scriptable.", bad: false });
    } catch {
      setNotice({ text: "ההעתקה נחסמה. אפשר לסמן את הסקריפט למטה ולהעתיק ידנית.", bad: true });
    }
  };

  return (
    <section className="card settings-card">
      <h2 className="ct"><Icon name="lock" size={20} />ווידג'ט למסך הנעילה</h2>
      <p className="auth-text">
        מוכנות לאימון, צעדים, דופק במנוחה ו־Body Battery על מסך הנעילה של האייפון, דרך האפליקציה החינמית{" "}
        <a href={SCRIPTABLE} target="_blank" rel="noreferrer">Scriptable</a>.
      </p>

      {script ? (
        <>
          <ol className="widget-steps">
            <li>מעתיקים את הסקריפט בכפתור שלמטה.</li>
            <li>ב־Scriptable לוחצים על +, מדביקים, וקוראים לסקריפט Garmin AI.</li>
            <li>במסך הנעילה: לחיצה ארוכה, "התאמה אישית", ומוסיפים וידג'ט מלבני של Scriptable.</li>
            <li>לוחצים על הווידג'ט ובוחרים ב־Script את Garmin AI. זה וידג'ט המוכנות.</li>
            <li>לצעדים, דופק ו־Body Battery מוסיפים וידג'ט שני, וכותבים ב־Parameter: <b>נתונים</b></li>
          </ol>
          <button className="auth-primary" onClick={copy}>העתקת הסקריפט</button>
          <textarea className="widget-script" dir="ltr" readOnly rows={4} value={script} aria-label="הסקריפט" />
          <p className="auth-note">הסקריפט כולל מפתח אישי לקריאת הנתונים האלה. לא כדאי לשתף אותו.</p>
        </>
      ) : status?.active ? (
        <p className="auth-text">מחובר. {status.last_used_at ? `שימוש אחרון: ${when(status.last_used_at)}` : "עוד לא היה בשימוש."}</p>
      ) : null}

      {!script && (
        <div className="settings-row">
          <button className={status?.active ? "settings-secondary" : "auth-primary"} disabled={busy || !status} onClick={create}>
            {status?.active ? "יצירת סקריפט חדש" : "יצירת הווידג'ט"}
          </button>
          {status?.active && <button className="settings-secondary danger" disabled={busy} onClick={revoke}>ניתוק</button>}
        </div>
      )}
      {notice && <p className={notice.bad ? "auth-error" : "settings-hint"} role="status">{notice.text}</p>}
    </section>
  );
}
