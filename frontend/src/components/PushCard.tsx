import { useEffect, useState, useSyncExternalStore } from "react";
import { canInstall, disablePush, enablePush, install, isIos, onInstallChange, pushState, type PushState } from "../push";
import { Icon } from "./icons";
import "./pushcard.css";

/**
 * Top of the notifications screen, on the website only: turn phone
 * notifications on or off, or - on an iPhone in a Safari tab, where they
 * can't exist yet - how to add the app to the home screen first.
 */
export function PushCard() {
  const [state, setState] = useState<PushState | null>(null);
  const [busy, setBusy] = useState(false);
  const installable = useSyncExternalStore(onInstallChange, canInstall);

  useEffect(() => {
    void pushState().then(setState).catch(() => setState("unsupported"));
  }, []);

  if (state === null || state === "server-off") return null;

  const run = async (action: () => Promise<PushState | void>) => {
    setBusy(true);
    try {
      const next = await action();
      setState(next ?? (await pushState()));
    } catch {
      setState(await pushState().catch(() => "off" as PushState));
    } finally {
      setBusy(false);
    }
  };

  if (state === "ios-install") {
    return (
      <section className="push-card">
        <div className="push-card-head">
          <Icon name="bell" size={20} />
          <h2>התראות במכשיר הזה</h2>
        </div>
        <p>באייפון אפשר לקבל התראות רק מהאפליקציה שעל מסך הבית:</p>
        <ol className="push-steps">
          <li>לוחצים על כפתור השיתוף <Icon name="share" size={16} /> בתחתית Safari</li>
          <li>בוחרים "הוסף למסך הבית"</li>
          <li>פותחים את האפליקציה מהמסך הבית, וחוזרים לכאן</li>
        </ol>
      </section>
    );
  }

  return (
    <section className="push-card">
      <div className="push-card-head">
        <Icon name="bell" size={20} />
        <h2>התראות במכשיר הזה</h2>
        {state === "on" && <span className="push-on">פעיל</span>}
      </div>
      {state === "on" && (
        <>
          <p>הסיכומים, הודעות המאמן וההתראות יגיעו כהתראה במכשיר הזה, ולא יישלחו גם בטלגרם.</p>
          <button className="push-secondary" disabled={busy} onClick={() => void run(async () => { await disablePush(); return "off"; })}>
            כיבוי במכשיר הזה
          </button>
        </>
      )}
      {state === "off" && (
        <>
          <p>הסיכומים והודעות המאמן מגיעים כהתראה, גם כשהאתר סגור.</p>
          <button className="push-primary" disabled={busy} onClick={() => void run(enablePush)}>
            הפעלת התראות
          </button>
        </>
      )}
      {state === "denied" && (
        <p>ההתראות חסומות לאתר הזה. כדי לקבל אותן, צריך לאשר התראות בהגדרות {isIos() ? "של האייפון, תחת האפליקציה" : "של הדפדפן, באתר הזה"}.</p>
      )}
      {state === "unsupported" && <p>הדפדפן הזה לא תומך בהתראות. ההודעות ימשיכו להופיע כאן, במסך ההתראות.</p>}
      {installable && (
        <button className="push-secondary push-install" onClick={() => void install()}>
          <Icon name="download" size={16} />
          התקן כאפליקציה
        </button>
      )}
    </section>
  );
}
