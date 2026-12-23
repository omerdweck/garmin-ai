import { useEffect } from "react";
import type { Origin } from "../screens/Notifications";
import { refreshUnread, useUnread } from "../screens/Notifications";
import "../screens/notifications.css";
import "../screens/webauth.css";
import { tg } from "../telegram";
import { Icon } from "./icons";

/** Often enough that a post-workout message shows up while the app is open; cheap (one count). */
const POLL_MS = 60_000;

/**
 * The top bar of every tab: the Garmin Assistant wordmark on the left, the
 * person's Telegram photo and the notifications bell on the right (and, on
 * the website, a log-out button). The bell
 * carries the number of unread messages from the bot and opens the
 * notifications screen.
 */
export function AppBar({
  name,
  onAlerts,
  onLogout,
  onTelegram,
  onSettings,
  onAdmin,
}: {
  name: string;
  onAlerts(origin: Origin | null): void;
  /** Website only: inside Telegram there is nothing to log out of. */
  onLogout?: () => void;
  /** Website only: continue the same conversation in the bot. */
  onTelegram?: () => void;
  /** Website only: the settings page (in Telegram, the bot's own settings). */
  onSettings?: () => void;
  /** Website, admins only: the owner's dashboard. */
  onAdmin?: () => void;
}) {
  const unread = useUnread();
  const photo = tg?.initDataUnsafe.user?.photo_url;
  const initial = (name || tg?.initDataUnsafe.user?.first_name || "").trim().charAt(0);

  // Every minute, and the moment the app comes back to the front: a phone
  // that slept through the poll would otherwise show an old number until the
  // next one.
  useEffect(() => {
    void refreshUnread();
    const timer = window.setInterval(() => void refreshUnread(), POLL_MS);
    const onVisible = () => {
      if (document.visibilityState === "visible") void refreshUnread();
    };
    document.addEventListener("visibilitychange", onVisible);
    window.addEventListener("focus", onVisible);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener("visibilitychange", onVisible);
      window.removeEventListener("focus", onVisible);
    };
  }, []);

  const count = unread ?? 0;
  return (
    <div className="app-bar">
      <div className="app-actions">
        {onLogout && <button className="icon-button in-side in-settings" onClick={onLogout} aria-label="התנתקות" title="התנתקות"><Icon name="logout" size={19} /></button>}
        {onTelegram && <button className="icon-button in-side in-settings" onClick={onTelegram} aria-label="המשך בטלגרם" title="המשך בטלגרם"><Icon name="send" size={19} /></button>}
        {onAdmin && (
          <button className="icon-button in-side" onClick={onAdmin} aria-label="לוח ניהול" title="לוח ניהול">
            <Icon name="gauge" size={20} />
          </button>
        )}
        {onSettings && (
          <button className="icon-button in-side" onClick={onSettings} aria-label="הגדרות">
            <Icon name="gear" size={20} />
          </button>
        )}
        <span className="avatar" aria-hidden="true">
          {photo ? <img src={photo} alt="" referrerPolicy="no-referrer" /> : initial || <Icon name="heart" size={18} />}
        </span>
        <button
          className="icon-button"
          onClick={(e) => {
            // The bell's centre: the notifications screen grows out of it.
            const r = e.currentTarget.getBoundingClientRect();
            onAlerts({ x: r.left + r.width / 2, y: r.top + r.height / 2 });
          }} aria-label={count ? `התראות, ${count} לא נקראו` : "התראות"}>
          <Icon name="bell" size={20} />
          {count > 0 && <span className="badge count num" aria-hidden="true">{count > 99 ? "99+" : count}</span>}
        </button>
      </div>
      <div className="brand" aria-label="Garmin Assistant"><b>Garmin</b><span>Assistant</span></div>
    </div>
  );
}
