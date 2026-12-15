import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useState } from "react";
import { authenticate, LoggedOutError, NotMemberError, openTelegram, webAuth, webMe } from "./api";
import { AppBar } from "./components/AppBar";
import { TabBar, type Tab } from "./components/TabBar";
import { RangeProvider } from "./range";
import { reducedMotion } from "./hooks/useCountUp";
import { Notifications, type NotificationLink, type Origin } from "./screens/Notifications";
import { Records } from "./screens/Records";
import { Today } from "./screens/Today";
import { takeTokenFromUrl, WebAuth, type WebStart } from "./screens/WebAuth";
import { activityFromUrl, NavContext, scrollToFocus, type Nav } from "./nav";
import { tg } from "./telegram";

// The charts library is most of the download (~280 KB). Loaded only when a
// tab with charts opens, so the home tab appears at once on a slow phone.
const Workouts = lazy(() => import("./screens/Workouts").then((m) => ({ default: m.Workouts })));
const Health = lazy(() => import("./screens/Health").then((m) => ({ default: m.Health })));
const Goals = lazy(() => import("./screens/Goals").then((m) => ({ default: m.Goals })));
const ActivityPage = lazy(() => import("./screens/ActivityPage").then((m) => ({ default: m.ActivityPage })));

type Session =
  | { state: "loading" }
  | { state: "web-auth"; start: WebStart } // a browser with no session: the login screens
  | { state: "not-member" } // Telegram knows them, we don't (403)
  | { state: "error" }
  | { state: "ready"; name: string; garminLinked: boolean };

// Read before anything else runs, so an emailed token leaves the address bar at once.
const webStart: WebStart | null = tg ? null : takeTokenFromUrl();

function useSession(): [Session, () => void, () => void] {
  const [session, setSession] = useState<Session>({ state: "loading" });

  const loadWeb = useCallback(() => {
    setSession({ state: "loading" });
    webMe()
      .then((me) => setSession({ state: "ready", name: me.display_name, garminLinked: me.garmin_linked }))
      .catch((err) => {
        if (err instanceof LoggedOutError) setSession({ state: "web-auth", start: { kind: "login" } });
        else if (err instanceof NotMemberError) setSession({ state: "not-member" });
        else setSession({ state: "error" });
      });
  }, []);

  const logOut = useCallback(() => {
    void webAuth.logout().finally(() => setSession({ state: "web-auth", start: { kind: "login" } }));
  }, []);

  useEffect(() => {
    if (!tg) {
      // `npm run dev` with ?demo: the screens without data or a login, so
      // layout work needs neither a phone nor a backend. Never in production.
      if (import.meta.env.DEV && new URLSearchParams(location.search).has("demo")) {
        setSession({ state: "ready", name: "", garminLinked: true });
      } else if (webStart && webStart.kind !== "login") {
        // An emailed link: its own screen first, whether or not someone is logged in.
        setSession({ state: "web-auth", start: webStart });
      } else {
        loadWeb();
      }
      return;
    }
    authenticate()
      .then((me) => setSession({ state: "ready", name: me.first_name, garminLinked: me.garmin_linked }))
      .catch((err) => setSession({ state: err instanceof NotMemberError ? "not-member" : "error" }));
  }, [loadWeb]);

  return [session, loadWeb, logOut];
}

/**
 * Telegram's own back button (top of the window) instead of one drawn in
 * the page. The notifications screen closes back to the tab under it; an
 * open workout closes back to the tab it came from; any tab other than
 * home goes back home.
 */
function useTelegramBack(tab: Tab, layered: boolean, back: () => void) {
  useEffect(() => {
    if (!tg) return;
    if (tab === "today" && !layered) {
      tg.BackButton.hide();
      return;
    }
    tg.BackButton.show();
    tg.BackButton.onClick(back);
    return () => tg?.BackButton.offClick(back);
  }, [tab, layered, back]);
}

/**
 * While the notifications screen is up, the page under it must not scroll
 * with the finger - and must be exactly where it was when the screen
 * closes. Locking the root's overflow resets the window's scroll in some
 * engines, so the position is put back explicitly.
 */
function useScrollLock(locked: boolean) {
  useLayoutEffect(() => {
    if (!locked) return;
    const y = window.scrollY;
    document.documentElement.classList.add("notif-locked");
    return () => {
      document.documentElement.classList.remove("notif-locked");
      window.scrollTo(0, y);
    };
  }, [locked]);
}

function Message({ title, text }: { title: string; text: string }) {
  return (
    <main className="center">
      <div>
        <div className="brand"><b>Garmin</b><span>Assistant</span></div>
        <h1>{title}</h1>
        <p>{text}</p>
      </div>
    </main>
  );
}

/** Website only: the bot, joined to this same account (api.ts, openTelegram). */
function continueInTelegram() {
  openTelegram().catch(() => window.alert("לא הצלחנו לפתוח את טלגרם כרגע. נסה שוב בעוד רגע."));
}

function LogoutCorner({ onLogout }: { onLogout(): void }) {
  return (
    <button className="logout-button" style={{ position: "fixed", top: 16, insetInlineEnd: 16 }} onClick={onLogout}>
      התנתק
    </button>
  );
}

export function App() {
  const [session, loadWeb, logOut] = useSession();
  // Opened from a post-workout message (?activity=123): straight to that workout.
  const [activityId, setActivityId] = useState<number | null>(activityFromUrl);
  const [tab, setTab] = useState<Tab>(() => (activityFromUrl() ? "workouts" : "today"));
  // The bell's screen. Drawn over the tab rather than instead of it, so
  // closing it leaves the tab - and how far down it was scrolled - as it was.
  // `closing` keeps it on screen for its exit, which runs the entry backwards
  // into the bell it came out of.
  const [notifications, setNotifications] = useState<{ origin: Origin | null; closing: boolean } | null>(null);
  const notificationsOpen = notifications !== null;
  const openNotifications = useCallback((origin: Origin | null) => setNotifications({ origin, closing: false }), []);
  const closeNotifications = useCallback(() => {
    if (reducedMotion()) setNotifications(null);
    else setNotifications((n) => (n ? { ...n, closing: true } : n));
  }, []);
  const back = useCallback(() => {
    if (notificationsOpen) closeNotifications();
    else if (activityId !== null) setActivityId(null);
    else setTab("today");
  }, [activityId, notificationsOpen, closeNotifications]);
  useTelegramBack(tab, activityId !== null || notificationsOpen, back);
  useScrollLock(notificationsOpen);

  // A card that sends the user somewhere can name a spot to scroll to.
  const [focus, setFocus] = useState<string | null>(null);
  const nav = useMemo<Nav>(() => ({
    openTab(next, target) {
      setActivityId(null);
      setTab(next);
      setFocus(target ?? null);
    },
    openActivity: (id) => setActivityId(id),
  }), []);

  useEffect(() => {
    window.scrollTo(0, 0);
    if (!focus || activityId !== null) return;
    const cancel = scrollToFocus(focus);
    setFocus(null);
    return cancel;
  }, [tab, activityId]); // eslint-disable-line react-hooks/exhaustive-deps

  // A tapped notification: close the screen, then go where it points.
  const fromNotification = useCallback((link: NotificationLink) => {
    // Going somewhere is its own transition; only a plain close shrinks back.
    if (!link) return closeNotifications();
    setNotifications(null);
    if (link.type === "activity") {
      nav.openActivity(link.id);
      return;
    }
    const target = link.tab as Tab;
    if (target === tab) {
      // Same tab: nothing changes for the effect above to react to, so
      // scroll here - once the overlay is gone and the page can scroll.
      requestAnimationFrame(() => (link.focus ? scrollToFocus(link.focus) : window.scrollTo(0, 0)));
      return;
    }
    nav.openTab(target, link.focus);
  }, [nav, tab, closeNotifications]);

  switch (session.state) {
    case "loading":
      return <Message title="…" text="" />;
    case "web-auth":
      return <WebAuth start={session.start} onLoggedIn={loadWeb} />;
    case "not-member":
      return tg
        ? <Message title="עוד לא מחובר" text="פתח את הבוט וחבר את Garmin." />
        : <Message title="החשבון לא פעיל" text="החשבון הזה הושבת. לפרטים, פנה למנהל." />;
    case "error":
      return <Message title="משהו השתבש" text={tg ? "נסה לסגור ולפתוח שוב." : "נסה לרענן את הדף."} />;
  }

  if (!session.garminLinked) {
    return (
      <>
        {tg ? (
          <Message title={`שלום ${session.name}`.trim()} text="כדי לראות נתונים, חבר את Garmin בבוט." />
        ) : (
          <main className="center">
            <div>
              <div className="brand"><b>Garmin</b><span>Assistant</span></div>
              <h1>{`שלום ${session.name}`.trim()}</h1>
              <p>החשבון מוכן. כדי לראות נתונים, חבר את Garmin דרך הבוט בטלגרם - זה לוקח דקה.</p>
              <button className="telegram-button large" onClick={continueInTelegram}>המשך בטלגרם ✈️</button>
            </div>
          </main>
        )}
        {!tg && <LogoutCorner onLogout={logOut} />}
      </>
    );
  }

  if (activityId !== null) {
    return (
      <NavContext.Provider value={nav}>
        <Suspense fallback={<div className="skeleton" style={{ height: 420, margin: 16 }} />}>
          <ActivityPage id={activityId} />
        </Suspense>
      </NavContext.Provider>
    );
  }

  return (
    <NavContext.Provider value={nav}>
    <RangeProvider>
      <main className="app" inert={notificationsOpen}>
        <AppBar name={session.name} onAlerts={openNotifications} onLogout={tg ? undefined : logOut} onTelegram={tg ? undefined : continueInTelegram} />
        {tab === "today" && <Today name={session.name} />}
        <Suspense fallback={<div className="skeleton" style={{ height: 240, marginTop: 60 }} />}>
          {tab === "workouts" && <Workouts />}
          {tab === "health" && <Health />}
          {tab === "goals" && <Goals />}
        </Suspense>
        {tab === "records" && <Records />}
      </main>
      <TabBar active={tab} onChange={setTab} />
      {notifications && (
        <Notifications
          onNavigate={fromNotification}
          origin={notifications.origin}
          closing={notifications.closing}
          onClosed={() => setNotifications(null)}
        />
      )}
    </RangeProvider>
    </NavContext.Provider>
  );
}
