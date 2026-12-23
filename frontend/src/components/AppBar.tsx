import { useEffect } from "react";
import type { Origin } from "../screens/Notifications";
import { refreshUnread, useUnread } from "../screens/Notifications";
import "../screens/notifications.css";
import "../screens/webauth.css";
import { Icon } from "./icons";
import { Profile, type AccountActions } from "./Profile";

/** Often enough that a post-workout message shows up while the app is open; cheap (one count). */
const POLL_MS = 60_000;

/**
 * The top bar of every tab: the wordmark, the person's circle with the
 * account menu behind it, and the bell with the number of new messages.
 */
export function AppBar({ onAlerts, ...person }: { name: string; email?: string | null; onAlerts(origin: Origin | null): void } & AccountActions) {
  const count = useUnread() ?? 0;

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

  return (
    <div className="app-bar">
      <div className="app-actions">
        <Profile {...person} />
        <button
          className="icon-button"
          onClick={(e) => {
            // The bell's centre: the notifications screen grows out of it.
            const r = e.currentTarget.getBoundingClientRect();
            onAlerts({ x: r.left + r.width / 2, y: r.top + r.height / 2 });
          }} aria-label={count ? `התראות, ${count} חדשות` : "התראות"}>
          <Icon name="bell" size={20} />
          {count > 0 && <span className="badge count num" aria-hidden="true">{count > 99 ? "99+" : count}</span>}
        </button>
      </div>
      <div className="brand" aria-label="Garmin Assistant"><b>Garmin</b><span>Assistant</span></div>
    </div>
  );
}
