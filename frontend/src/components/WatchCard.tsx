/** Linking the watch app: the digits it shows are typed here, and a lost watch is disconnected here. */

import { useEffect, useState } from "react";
import { ApiError, LoggedOutError, watchApi, type WatchDevice } from "../api";
import { Icon } from "./icons";

const day = (iso: string) => new Date(iso).toLocaleDateString("he-IL", { dateStyle: "short" });

export function WatchCard({ onLoggedOut }: { onLoggedOut(): void }) {
  const [rows, setRows] = useState<WatchDevice[]>([]);
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [confirming, setConfirming] = useState<number | null>(null);
  const [notice, setNotice] = useState<{ text: string; bad: boolean } | null>(null);

  useEffect(() => {
    watchApi.devices().then(setRows).catch((err) => err instanceof LoggedOutError && onLoggedOut());
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const run = async (action: () => Promise<string>) => {
    setBusy(true);
    setNotice(null);
    try {
      setNotice({ text: await action(), bad: false });
      setConfirming(null);
    } catch (err) {
      if (err instanceof LoggedOutError) return onLoggedOut();
      setNotice({ text: err instanceof ApiError ? err.message : "אין חיבור לשרת. אפשר לנסות שוב.", bad: true });
    } finally {
      setBusy(false);
    }
  };

  const connect = () =>
    run(async () => {
      const { name } = await watchApi.confirm(code);
      setCode("");
      setRows(await watchApi.devices());
      return `${name} מחובר. המסך בשעון יתעדכן בעוד כמה שניות.`;
    });

  const remove = (id: number) =>
    run(async () => {
      setRows(await watchApi.remove(id));
      return "השעון נותק.";
    });

  return (
    <section className="card settings-card">
      <h2 className="ct"><Icon name="watch" size={20} />אפליקציית השעון</h2>
      <p className="auth-text">פותחים את האפליקציה בשעון ומקלידים כאן את הקוד שמופיע בה.</p>
      {rows.length > 0 && (
        <ul className="passkey-list">
          {rows.map((w) => (
            <li key={w.id}>
              <span>
                <strong>{w.name}</strong>
                <small>חובר {day(w.created_at)} · שימוש אחרון {day(w.last_used_at)}</small>
              </span>
              {confirming === w.id ? (
                <span className="passkey-confirm">
                  <button className="settings-secondary danger" disabled={busy} onClick={() => remove(w.id)}>ניתוק</button>
                  <button className="settings-secondary" disabled={busy} onClick={() => setConfirming(null)}>ביטול</button>
                </span>
              ) : (
                <button className="icon-only" aria-label={`ניתוק ${w.name}`} disabled={busy} onClick={() => setConfirming(w.id)}>
                  <Icon name="trash" size={18} />
                </button>
              )}
            </li>
          ))}
        </ul>
      )}
      <form className="settings-row" onSubmit={(e) => { e.preventDefault(); connect(); }}>
        <label className="auth-field">
          קוד מהשעון
          <input
            dir="ltr"
            inputMode="numeric"
            autoComplete="off"
            maxLength={7}
            placeholder="000000"
            value={code}
            onChange={(e) => setCode(e.target.value.replace(/[^\d ]/g, ""))}
          />
        </label>
        <button className="auth-primary" disabled={busy || code.replace(/\D/g, "").length !== 6}>
          {busy ? "רגע…" : "חיבור השעון"}
        </button>
      </form>
      {notice && <p className={notice.bad ? "auth-error" : "settings-hint"} role="status">{notice.text}</p>}
    </section>
  );
}
