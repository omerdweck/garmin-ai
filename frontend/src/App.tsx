import { Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { authenticate, LoggedOutError, NotMemberError, openTelegram, webAuth, webMe } from "./api";
import { forgetAvatar } from "./avatar";
import { AppBar } from "./components/AppBar";
import { Icon } from "./components/icons";
import { TABS, TabBar, WEB_TABS, type Tab } from "./components/TabBar";
import { g, setGender, useGender } from "./gender";
import { lazyPage } from "./lazyPage";
import { RangeProvider } from "./range";
import { reducedMotion } from "./hooks/useCountUp";
import { Notifications, type NotificationLink, type Origin } from "./screens/Notifications";
import { Records } from "./screens/Records";
import { Today } from "./screens/Today";
import { takeTokenFromUrl, WebAuth, type WebStart } from "./screens/WebAuth";
import { GarminConnect } from "./screens/GarminConnect";
import { activityFromUrl, NavContext, scrollToFocus, type Nav } from "./nav";
import { disablePush } from "./push";
import { tg } from "./telegram";

// The charts library is most of the download (~280 KB). Loaded only when a
// tab with charts opens, so the home tab appears at once on a slow phone.
const Workouts = lazyPage(() => import("./screens/Workouts").then((m) => ({ default: m.Workouts })), "/?tab=workouts");
const Health = lazyPage(() => import("./screens/Health").then((m) => ({ default: m.Health })), "/?tab=health");
const Goals = lazyPage(() => import("./screens/Goals").then((m) => ({ default: m.Goals })), "/?tab=goals");
const Chat = lazyPage(() => import("./screens/Chat").then((m) => ({ default: m.Chat })), "/?tab=chat");
const Settings = lazyPage(() => import("./screens/Settings").then((m) => ({ default: m.Settings })), "/");
const Admin = lazyPage(() => import("./screens/Admin").then((m) => ({ default: m.Admin })), "/?admin=overview");
// The dashboard's screens, for ?admin=... links. Kept here so the dashboard itself loads only when opened.
const ADMIN_SECTIONS = ["overview", "users", "ai", "activity", "server", "issues", "feedback", "audit"] as const;
type AdminSection = (typeof ADMIN_SECTIONS)[number];
const isSection = (s: string | null): s is AdminSection => !!s && (ADMIN_SECTIONS as readonly string[]).includes(s);
const ActivityPage = lazyPage(() => import("./screens/ActivityPage").then((m) => ({ default: m.ActivityPage })), "/?tab=workouts");

type Session =
  | { state: "loading" }
  | { state: "web-auth"; start: WebStart } // a browser with no session: the login screens
  | { state: "not-member" } // Telegram knows them, we don't (403)
  | { state: "error" }
  | { state: "ready"; name: string; garminLinked: boolean; isAdmin?: boolean; email?: string | null };

// Read before anything else runs, so an emailed token leaves the address bar at once.
const webStart: WebStart | null = tg ? null : takeTokenFromUrl();

function useSession(): [Session, () => void, () => void] {
  const [session, setSession] = useState<Session>({ state: "loading" });

  const loadWeb = useCallback(() => {
    setSession({ state: "loading" });
    webMe()
      .then((me) => {
        setGender(me.gender);
        setSession({ state: "ready", name: me.display_name, garminLinked: me.garmin_linked, isAdmin: me.is_admin, email: me.email });
      })
      .catch((err) => {
        if (err instanceof LoggedOutError) setSession({ state: "web-auth", start: { kind: "login" } });
        else if (err instanceof NotMemberError) setSession({ state: "not-member" });
        else setSession({ state: "error" });
      });
  }, []);

  const logOut = useCallback(() => {
    // This browser stops getting the account's notifications first, while
    // the login that may turn them off still exists (a shared computer).
    void disablePush()
      .catch(() => {})
      .then(() => webAuth.logout())
      .finally(() => {
        forgetAvatar();
        setSession({ state: "web-auth", start: { kind: "login" } });
      });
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
      .then((me) => {
        setGender(me.gender);
        setSession({ state: "ready", name: me.first_name, garminLinked: me.garmin_linked });
      })
      .catch((err) => setSession({ state: err instanceof NotMemberError ? "not-member" : "error" }));
  }, [loadWeb]);

  // The session can end while a screen is open. Whatever request finds out,
  // and nobody caught it, brings the login screen instead of a form that
  // says "saving" for good.
  useEffect(() => {
    if (tg) return;
    const onRejection = (e: PromiseRejectionEvent) => {
      if (!(e.reason instanceof LoggedOutError)) return;
      e.preventDefault();
      setSession({ state: "web-auth", start: { kind: "login" } });
    };
    window.addEventListener("unhandledrejection", onRejection);
    return () => window.removeEventListener("unhandledrejection", onRejection);
  }, []);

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
 * The website has no Telegram back button, so a layered screen (the
 * notifications, an open workout) closes three ways, as in an app:
 *  - the back button drawn at the top (WebBackButton below)
 *  - Escape, on a computer
 *  - the browser's or the phone's own back - each layer is a history entry,
 *    so Android's back gesture closes the workout instead of leaving the app.
 * `depth` is how many layers are open; history follows it.
 */
function useWebBack(depth: number, back: () => void) {
  const backRef = useRef(back);
  backRef.current = back;
  const entries = useRef(0);
  const ignoreNextPop = useRef(false);

  useEffect(() => {
    if (tg) return;
    const onPop = () => {
      if (ignoreNextPop.current) {
        ignoreNextPop.current = false;
        return;
      }
      if (entries.current > 0) {
        entries.current -= 1;
        backRef.current();
      }
    };
    // One back per open layer, even if Escape is pressed twice before the
    // first one lands - a second history.back() would leave the app.
    let backing = false;
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== "Escape" || backing || entries.current === 0) return;
      backing = true;
      window.history.back();
    };
    const onPopDone = () => (backing = false);
    window.addEventListener("popstate", onPop);
    window.addEventListener("popstate", onPopDone);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("popstate", onPop);
      window.removeEventListener("popstate", onPopDone);
      window.removeEventListener("keydown", onKey);
    };
  }, []);

  useEffect(() => {
    if (tg) return;
    while (entries.current < depth) {
      window.history.pushState({ layer: entries.current + 1 }, "");
      entries.current += 1;
    }
    if (entries.current > depth) {
      // Closed from inside the page (a tapped notification, a link): drop
      // the history entries it leaves behind, without closing anything else.
      const extra = entries.current - depth;
      entries.current = depth;
      ignoreNextPop.current = true;
      window.history.go(-extra);
    }
  }, [depth]);
}

function WebBackButton() {
  return (
    <button className="web-back" aria-label="חזרה" onClick={() => window.history.back()}>
      <Icon name="chevronRight" size={22} stroke={2.2} />
    </button>
  );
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
  openTelegram().catch(() => window.alert("לא הצלחנו לפתוח את טלגרם כרגע. אפשר לנסות שוב בעוד רגע."));
}

function LogoutCorner({ onLogout }: { onLogout(): void }) {
  return (
    <button className="logout-button" style={{ position: "fixed", top: 16, insetInlineEnd: 16 }} onClick={onLogout}>
      התנתקות
    </button>
  );
}

/** Where a tapped phone notification asked to land, read once on load; then the URL is cleaned. */
const launch = (() => {
  const params = new URLSearchParams(window.location.search);
  const tabs: Tab[] = ["today", "workouts", "health", "goals", "records", ...(tg ? [] : (["chat"] as Tab[]))];
  const tab = params.get("tab") as Tab | null;
  const result = {
    tab: tab && tabs.includes(tab) ? tab : null,
    focus: params.get("focus"),
    notifications: params.get("open") === "notifications",
    // ?admin=issues: a critical incident pushed to the owner's phone (incidents.py).
    admin: params.get("admin"),
    activity: activityFromUrl(),
  };
  // Cleaned so closing the screen it opened, then reloading, doesn't open it again.
  const once = ["tab", "focus", "open", "source", "activity", "admin"];
  if (once.some((k) => params.has(k))) {
    once.forEach((k) => params.delete(k));
    const query = params.toString();
    window.history.replaceState(null, "", window.location.pathname + (query ? `?${query}` : ""));
  }
  return result;
})();

export function App() {
  const [session, loadWeb, logOut] = useSession();
  useGender(); // a changed form of address re-renders every screen
  // Opened from a post-workout message (?activity=123): straight to that workout.
  const [activityId, setActivityId] = useState<number | null>(launch.activity);
  // Or from a phone notification: ?tab=health&focus=metric-x, or
  // ?open=notifications (push.py's url_for).
  const [tab, setTab] = useState<Tab>(() => (launch.activity ? "workouts" : launch.tab ?? "today"));
  // The bell's screen. Drawn over the tab rather than instead of it, so
  // closing it leaves the tab - and how far down it was scrolled - as it was.
  // `closing` keeps it on screen for its exit, which runs the entry backwards
  // into the bell it came out of.
  const [notifications, setNotifications] = useState<{ origin: Origin | null; closing: boolean } | null>(
    () => (launch.notifications ? { origin: null, closing: false } : null),
  );
  const notificationsOpen = notifications !== null;
  // The website's settings page (the bot has its own under ⚙️).
  const [settingsOpen, setSettingsOpen] = useState(false);
  // The owner's dashboard (website only; the bot keeps /admin).
  const [adminOpen, setAdminOpen] = useState(() => isSection(launch.admin));
  const openNotifications = useCallback((origin: Origin | null) => setNotifications({ origin, closing: false }), []);
  const closeNotifications = useCallback(() => {
    if (reducedMotion()) setNotifications(null);
    else setNotifications((n) => (n ? { ...n, closing: true } : n));
  }, []);
  const back = useCallback(() => {
    if (notificationsOpen) closeNotifications();
    else if (settingsOpen) setSettingsOpen(false);
    else if (adminOpen) setAdminOpen(false);
    else if (activityId !== null) setActivityId(null);
    else setTab("today");
  }, [activityId, notificationsOpen, settingsOpen, adminOpen, closeNotifications]);
  useTelegramBack(tab, activityId !== null || notificationsOpen, back);
  useWebBack((activityId !== null ? 1 : 0) + (settingsOpen ? 1 : 0) + (adminOpen ? 1 : 0) + (notificationsOpen ? 1 : 0), back);
  useScrollLock(notificationsOpen);

  // A card that sends the user somewhere can name a spot to scroll to.
  const [focus, setFocus] = useState<string | null>(launch.focus);
  // What the next question to the coach is about (nav.openCoach).
  const [quote, setQuote] = useState<string | null>(null);
  const nav = useMemo<Nav>(() => ({
    openTab(next, target) {
      setActivityId(null);
      setTab(next);
      setFocus(target ?? null);
    },
    openActivity: (id) => setActivityId(id),
    openCoach(text) {
      setQuote(text ?? null);
      setActivityId(null);
      setTab("chat");
    },
  }), []);

  useEffect(() => {
    window.scrollTo(0, 0);
    if (!focus || activityId !== null) return;
    const cancel = scrollToFocus(focus);
    setFocus(null);
    return cancel;
  }, [tab, activityId]); // eslint-disable-line react-hooks/exhaustive-deps

  // A tapped notification: close the screen, then go where it points.
  const fromNotification = useCallback((link: NotificationLink, text?: string) => {
    // Going somewhere is its own transition; only a plain close shrinks back.
    if (!link) return closeNotifications();
    setNotifications(null);
    if (link.type === "activity") {
      nav.openActivity(link.id);
      return;
    }
    if (link.type === "coach") {
      nav.openCoach(text);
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
        ? <Message title="עוד לא מחובר" text="פותחים את הבוט ומחברים את Garmin." />
        : <Message title="החשבון לא פעיל" text="החשבון הזה הושבת. לפרטים, אפשר לפנות למנהל." />;
    case "error":
      return <Message title="משהו השתבש" text={tg ? "כדאי לסגור ולפתוח שוב." : "כדאי לרענן את הדף."} />;
  }

  if (!session.garminLinked) {
    return (
      <>
        {tg ? (
          <Message title={`שלום ${session.name}`.trim()} text={`כדי לראות נתונים, ${g("חבר", "חברי", "יש לחבר")} את Garmin בבוט.`} />
        ) : (
          <GarminConnect name={session.name} onConnected={loadWeb} onLoggedOut={logOut} onTelegram={continueInTelegram} />
        )}
        {!tg && <LogoutCorner onLogout={logOut} />}
      </>
    );
  }

  if (adminOpen && !tg && session.isAdmin) {
    return (
      <Suspense fallback={<div className="skeleton" style={{ height: 420, margin: 16 }} />}>
        <Admin initial={isSection(launch.admin) ? launch.admin : "overview"} />
        <WebBackButton />
      </Suspense>
    );
  }

  if (settingsOpen && !tg) {
    return (
      <Suspense fallback={<div className="skeleton" style={{ height: 420, margin: 16 }} />}>
        <Settings
          name={session.name}
          email={session.email}
          onLogout={logOut}
          onTelegram={continueInTelegram}
          onLoggedOut={logOut}
          onDeleted={() => {
            window.alert("החשבון נמחק, וכל המידע הוסר.");
            setSettingsOpen(false);
            logOut();
          }}
        />
        <WebBackButton />
      </Suspense>
    );
  }

  if (activityId !== null) {
    return (
      <NavContext.Provider value={nav}>
        <Suspense fallback={<div className="skeleton" style={{ height: 420, margin: 16 }} />}>
          <ActivityPage id={activityId} />
        </Suspense>
        {!tg && !notificationsOpen && <WebBackButton />}
      </NavContext.Provider>
    );
  }

  return (
    <NavContext.Provider value={nav}>
    <RangeProvider>
      <div className="shell" inert={notificationsOpen}>
      <main className="app">
        <AppBar name={session.name} email={session.email} onAlerts={openNotifications} onLogout={tg ? undefined : logOut} onTelegram={tg ? undefined : continueInTelegram} onSettings={tg ? undefined : () => setSettingsOpen(true)} onAdmin={!tg && session.isAdmin ? () => setAdminOpen(true) : undefined} />
        {tab === "today" && <Today name={session.name} />}
        <Suspense fallback={<div className="skeleton" style={{ height: 240, marginTop: 60 }} />}>
          {tab === "workouts" && <Workouts />}
          {tab === "health" && <Health />}
          {tab === "goals" && <Goals />}
          {tab === "chat" && !tg && <Chat onLoggedOut={logOut} quote={quote} onQuoteDone={() => setQuote(null)} />}
        </Suspense>
        {tab === "records" && <Records />}
      </main>
      </div>
      <TabBar active={tab} onChange={setTab} tabs={tg ? TABS : WEB_TABS} />
      {notifications && (
        <Notifications
          onNavigate={fromNotification}
          origin={notifications.origin}
          closing={notifications.closing}
          onClosed={() => setNotifications(null)}
        />
      )}
      {notifications && !notifications.closing && !tg && <WebBackButton />}
    </RangeProvider>
    </NavContext.Provider>
  );
}
