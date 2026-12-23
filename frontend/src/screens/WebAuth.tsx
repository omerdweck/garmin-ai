/**
 * The website's way in: login, signup, the email links, password reset.
 * Shown only outside Telegram - inside it, Telegram vouches for the person.
 *
 * Every screen here talks to /api/web/auth (api.ts, webAuth). The answers
 * that would tell a stranger whether an address is registered (signup,
 * forgot password) are the same "check your email" for everyone; the
 * difference is told only to the inbox.
 */

import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import { ApiError, webAuth } from "../api";
import { loginWithPasskey, passkeysSupported } from "../passkeys";
import { Icon } from "../components/icons";
import "./webauth.css";

export type WebStart =
  | { kind: "login" }
  | { kind: "verify"; token: string }
  | { kind: "reset"; token: string }
  | { kind: "link"; token: string }; // from the bot's /website: an existing member adds a website login

type View =
  | "login"
  | "register"
  | "forgot"
  | "reset"
  | "link"
  | "link-check-email"
  | "linked"
  | "verifying"
  | "check-email"
  | "verified"
  | "verify-failed"
  | "reset-done"
  | "pending";

const MIN_PASSWORD = 10;

/**
 * Tokens arrive in the address bar from an email link (?verify=, ?reset=).
 * Read once and removed at once: left there, they would end up in the
 * browser's history and in any screenshot of the page.
 */
export function takeTokenFromUrl(): WebStart {
  const url = new URL(window.location.href);
  for (const kind of ["verify", "reset", "link"] as const) {
    const token = url.searchParams.get(kind);
    if (!token) continue;
    url.searchParams.delete(kind);
    window.history.replaceState(null, "", url.pathname + url.search + url.hash);
    return { kind, token };
  }
  return { kind: "login" };
}

export function WebAuth({ start, onLoggedIn }: { start: WebStart; onLoggedIn(): void }) {
  const [view, setView] = useState<View>(() =>
    start.kind === "verify" ? "verifying" : start.kind === "login" ? "login" : start.kind,
  );
  const token = start.kind === "login" ? "" : start.token;

  // The verification link is used up by opening it: once, even in React's
  // development double-render.
  const verified = useRef(false);
  useEffect(() => {
    if (start.kind !== "verify" || verified.current) return;
    verified.current = true;
    webAuth.verify(token).then(
      (status) => setView(status === "linked" ? "linked" : "verified"),
      () => setView("verify-failed"),
    );
  }, [start.kind, token]);

  switch (view) {
    case "login":
      return <Login go={setView} onLoggedIn={onLoggedIn} />;
    case "register":
      return <Register go={setView} />;
    case "forgot":
      return <Forgot go={setView} />;
    case "reset":
      return <Reset token={token} go={setView} />;
    case "link":
      return <Link token={token} go={setView} />;
    case "link-check-email":
      return (
        <Notice title="המייל בדרך" go={setView}>
          שלחנו קישור אימות לכתובת שבחרת. אחרי שפותחים אותו, אפשר להתחבר לאתר עם המייל והסיסמה החדשים.
          <SenderHint />
        </Notice>
      );
    case "linked":
      return (
        <Notice title="החשבון מחובר" go={setView}>
          מעכשיו אפשר להתחבר לאתר עם המייל והסיסמה שבחרת. אותם נתונים ואותה שיחה עם המאמן, כמו בטלגרם.
        </Notice>
      );
    case "verifying":
      return <Notice title="מאמת…" />;
    case "check-email":
      return (
        <Notice title="המייל בדרך" go={setView}>
          אם הכתובת תקינה, שלחנו אליה מייל עם קישור.
          <SenderHint />
        </Notice>
      );
    case "verified":
      return (
        <Notice title="המייל אומת" go={setView}>
          הבקשה שלך עברה לאישור. נשלח לך מייל ברגע שהיא תאושר, ואז אפשר יהיה להתחבר.
          <SenderHint waiting />
        </Notice>
      );
    case "verify-failed":
      return (
        <Notice title="הקישור לא תקף" go={setView}>
          ייתכן שכבר השתמשת בו, או שעברו יותר מ־24 שעות. אפשר להירשם שוב עם אותה כתובת.
        </Notice>
      );
    case "reset-done":
      return (
        <Notice title="הסיסמה עודכנה" go={setView}>
          נותקת מכל המכשירים. אפשר להתחבר עכשיו עם הסיסמה החדשה.
        </Notice>
      );
    case "pending":
      return (
        <Notice title="עוד רגע…" go={setView}>
          החשבון עוד לא פעיל: צריך לאשר את המייל ששלחנו, ובהרשמה חדשה גם לחכות לאישור. נעדכן אותך במייל.
          <SenderHint waiting />
        </Notice>
      );
  }
}

// --- which address to look for ---------------------------------------------------

let senderCache: Promise<string | null> | null = null;

/**
 * Under every "we sent you an email": who it comes from, and that it may be
 * in spam. Our mail comes from a plain Gmail account people have never
 * seen, which is exactly what both people and spam filters distrust.
 */
function SenderHint({ waiting = false }: { waiting?: boolean }) {
  const [sender, setSender] = useState<string | null>(null);
  useEffect(() => {
    senderCache ??= webAuth.sender().catch(() => null);
    void senderCache.then(setSender);
  }, []);
  return (
    <span className="sender-hint">
      {sender && (
        <>
          {waiting ? "המייל יגיע מהכתובת" : "המייל נשלח מהכתובת"}{" "}
          <bdi className="sender-address">{sender}</bdi>
          {" "}בשם Garmin Assistant.{" "}
        </>
      )}
      {waiting
        ? "אם הוא לא מגיע, כדאי לבדוק בתיקיית הספאם ולסמן אותו כ\"לא ספאם\"."
        : "לא הגיע תוך כמה דקות? כדאי לבדוק בתיקיית הספאם (או בלשונית \"קידומי מכירות\" של Gmail), ולסמן אותו כ\"לא ספאם\" כדי שהבאים יגיעו לתיבה."}
    </span>
  );
}

// --- the screens ---------------------------------------------------------------

type Go = (view: View) => void;

function Login({ go, onLoggedIn }: { go: Go; onLoggedIn(): void }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const form = useSubmit(async () => {
    try {
      await webAuth.login(email, password);
      onLoggedIn();
    } catch (err) {
      if (err instanceof ApiError && err.status === 403) return go("pending");
      throw err;
    }
  });

  return (
    <Shell title="התחברות">
      <form onSubmit={form.submit} className="auth-form">
        <Field label="מייל" type="email" autoComplete="username" value={email} onChange={setEmail} />
        <Field label="סיסמה" type="password" autoComplete="current-password" value={password} onChange={setPassword} />
        <FormError error={form.error} />
        <button className="auth-primary" disabled={form.busy}>התחברות</button>
      </form>
      <PasskeyLogin onLoggedIn={onLoggedIn} />
      <div className="auth-links">
        <button type="button" onClick={() => go("forgot")}>שכחתי סיסמה</button>
        <button type="button" onClick={() => go("register")}>אין לך חשבון? הרשמה</button>
      </div>
    </Shell>
  );
}

/** Face ID / fingerprint: only where the browser can do it, and only once one was added in Settings. */
function PasskeyLogin({ onLoggedIn }: { onLoggedIn(): void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  if (!passkeysSupported()) return null;

  const start = async () => {
    setBusy(true);
    setError(null);
    try {
      await loginWithPasskey();
      onLoggedIn();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "אין חיבור לשרת. אפשר לנסות שוב.");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="auth-passkey">
      <button type="button" className="auth-passkey-btn" disabled={busy} onClick={start}>
        <Icon name="key" size={18} />כניסה עם Face ID או טביעת אצבע
      </button>
      <FormError error={error} />
    </div>
  );
}

function Register({ go }: { go: Go }) {
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [terms, setTerms] = useState(false);
  const form = useSubmit(async () => {
    await webAuth.register(email, password, name.trim(), terms);
    go("check-email");
  });

  return (
    <Shell title="הרשמה">
      <form onSubmit={form.submit} className="auth-form">
        <Field label="שם" autoComplete="given-name" value={name} onChange={setName} maxLength={60} />
        <Field label="מייל" type="email" autoComplete="email" value={email} onChange={setEmail} />
        <Field
          label="סיסמה"
          type="password"
          autoComplete="new-password"
          value={password}
          onChange={setPassword}
          minLength={MIN_PASSWORD}
          hint={`לפחות ${MIN_PASSWORD} תווים`}
        />
        <label className="auth-check">
          <input type="checkbox" checked={terms} onChange={(e) => setTerms(e.target.checked)} required />
          <span>קראתי ואני מסכים לתנאי השימוש ולמדיניות הפרטיות</span>
        </label>
        <FormError error={form.error} />
        <button className="auth-primary" disabled={form.busy}>שליחת הבקשה</button>
      </form>
      <p className="auth-note">כל בקשה עוברת אישור ידני לפני שאפשר להתחבר.</p>
      <div className="auth-links">
        <button type="button" onClick={() => go("login")}>כבר יש לך חשבון? התחברות</button>
      </div>
    </Shell>
  );
}

/** Opened from the bot's /website link: the same account, plus an email and a password. */
function Link({ token, go }: { token: string; go: Go }) {
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const form = useSubmit(async () => {
    await webAuth.link(token, email, password, name.trim());
    go("link-check-email");
  });

  return (
    <Shell title="כניסה לאתר">
      <p className="auth-text auth-lead">
        כאן קובעים מייל וסיסמה לחשבון שלך מהטלגרם. באתר יחכו לך אותם נתונים ואותה שיחה עם המאמן.
      </p>
      <form onSubmit={form.submit} className="auth-form">
        <Field label="שם" autoComplete="given-name" value={name} onChange={setName} maxLength={60} />
        <Field label="מייל" type="email" autoComplete="email" value={email} onChange={setEmail} />
        <Field
          label="סיסמה"
          type="password"
          autoComplete="new-password"
          value={password}
          onChange={setPassword}
          minLength={MIN_PASSWORD}
          hint={`לפחות ${MIN_PASSWORD} תווים`}
        />
        <FormError error={form.error} />
        <button className="auth-primary" disabled={form.busy}>המשך</button>
      </form>
    </Shell>
  );
}

function Forgot({ go }: { go: Go }) {
  const [email, setEmail] = useState("");
  const form = useSubmit(async () => {
    await webAuth.forgot(email);
    go("check-email");
  });

  return (
    <Shell title="איפוס סיסמה">
      <form onSubmit={form.submit} className="auth-form">
        <Field label="מייל" type="email" autoComplete="email" value={email} onChange={setEmail} />
        <FormError error={form.error} />
        <button className="auth-primary" disabled={form.busy}>שליחת קישור לאיפוס</button>
      </form>
      <div className="auth-links">
        <button type="button" onClick={() => go("login")}>חזרה להתחברות</button>
      </div>
    </Shell>
  );
}

function Reset({ token, go }: { token: string; go: Go }) {
  const [password, setPassword] = useState("");
  const [again, setAgain] = useState("");
  const form = useSubmit(async () => {
    if (password !== again) throw new ApiError(0, "הסיסמאות לא זהות.");
    await webAuth.reset(token, password);
    go("reset-done");
  });

  return (
    <Shell title="סיסמה חדשה">
      <form onSubmit={form.submit} className="auth-form">
        <Field
          label="סיסמה חדשה"
          type="password"
          autoComplete="new-password"
          value={password}
          onChange={setPassword}
          minLength={MIN_PASSWORD}
          hint={`לפחות ${MIN_PASSWORD} תווים`}
        />
        <Field label="שוב, לאימות" type="password" autoComplete="new-password" value={again} onChange={setAgain} />
        <FormError error={form.error} />
        <button className="auth-primary" disabled={form.busy}>עדכן סיסמה</button>
      </form>
    </Shell>
  );
}

// --- pieces ----------------------------------------------------------------------

function Shell({ title, children }: { title: string; children: ReactNode }) {
  return (
    <main className="auth-page">
      <div className="brand" aria-label="Garmin Assistant"><b>Garmin</b><span>Assistant</span></div>
      <section className="card auth-card">
        <h1>{title}</h1>
        {children}
      </section>
    </main>
  );
}

function Notice({ title, go, children }: { title: string; go?: Go; children?: ReactNode }) {
  return (
    <Shell title={title}>
      {children && <p className="auth-text">{children}</p>}
      {go && (
        <div className="auth-links">
          <button type="button" onClick={() => go("login")}>להתחברות</button>
        </div>
      )}
    </Shell>
  );
}

function Field(props: {
  label: string;
  value: string;
  onChange(value: string): void;
  type?: string;
  autoComplete?: string;
  minLength?: number;
  maxLength?: number;
  hint?: string;
}) {
  return (
    <label className="auth-field">
      <span>{props.label}</span>
      <input
        type={props.type ?? "text"}
        value={props.value}
        onChange={(e) => props.onChange(e.target.value)}
        autoComplete={props.autoComplete}
        minLength={props.minLength}
        maxLength={props.maxLength ?? 200}
        dir={props.type === "email" || props.type === "password" ? "ltr" : "auto"}
        required
      />
      {props.hint && <small>{props.hint}</small>}
    </label>
  );
}

function FormError({ error }: { error: string | null }) {
  return error ? <p className="auth-error" role="alert">{error}</p> : null;
}

/** A form's submit: one request at a time, and the API's message shown if it says no. */
function useSubmit(action: () => Promise<void>) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : "אין חיבור לשרת. אפשר לנסות שוב.");
    } finally {
      setBusy(false);
    }
  };
  return { busy, error, submit };
}
