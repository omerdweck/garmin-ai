import { useEffect, useRef, useState } from "react";
import { useSync } from "../hooks/useSync";
import { hapticSelect } from "../telegram";
import { AvatarSettings, Face, useFace } from "./AvatarSettings";
import { Icon, type IconName } from "./icons";
import { Sheet } from "./Sheet";
import { SyncToast } from "./SyncToast";
import "./profile.css";

export type AccountActions = {
  /** Website only: Telegram has its own settings, and nothing to log out of. */
  onLogout?: () => void;
  onTelegram?: () => void;
  onSettings?: () => void;
  onAdmin?: () => void;
};

/** The person's circle beside the bell, and the small menu behind it. */
export function Profile({ name, email, ...account }: { name: string; email?: string | null } & AccountActions) {
  const [open, setOpen] = useState(false);
  const [settings, setSettings] = useState(false);
  const box = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const sync = useSync();

  const face = useFace(name, email);

  useEffect(() => {
    if (!open) return;
    const outside = (e: Event) => !box.current?.contains(e.target as Node) && setOpen(false);
    document.addEventListener("pointerdown", outside);
    box.current?.querySelector<HTMLElement>(".profile-menu button")?.focus({ preventScroll: true });
    return () => document.removeEventListener("pointerdown", outside);
  }, [open]);

  const rows: [IconName, string, (() => void) | undefined][] = [
    // The Mini App has no settings screen: the rest of them are in the bot.
    ["gear", "הגדרות", account.onSettings ?? (() => setSettings(true))],
    ["gauge", "לוח ניהול", account.onAdmin],
    ["send", "המשך בטלגרם", account.onTelegram],
    ["logout", "התנתקות", account.onLogout],
  ];

  return (
    <div
      className="profile" ref={box}
      onKeyDown={(e) => {
        if (e.key !== "Escape" || !open) return;
        e.stopPropagation();
        setOpen(false);
        button.current?.focus();
      }}
    >
      <button
        ref={button} type="button" className={`avatar${sync.syncing ? " syncing" : ""}`} aria-label="הפרופיל שלי"
        aria-haspopup="dialog" aria-expanded={open} onClick={() => { hapticSelect(); setOpen(!open); }}
      >
        <Face {...face} />
        {sync.stale && !sync.syncing && <span className="avatar-stale" aria-hidden="true" />}
      </button>

      {open && (
        <div className="profile-menu" role="dialog" aria-label="הפרופיל שלי">
          {(name || email) && <p className="profile-who"><b>{name || email}</b>{name && email && <bdi dir="ltr">{email}</bdi>}</p>}
          <button type="button" onClick={sync.sync} disabled={!sync.linked || sync.syncing}>
            <Icon name="sync" size={19} /><span>סנכרון<small className={sync.stale ? "stale" : undefined} role="status">{sync.text}</small>{sync.watch && <small>{sync.watch}</small>}</span>
          </button>
          {rows.map(([icon, label, run]) => run && (
            <button key={label} type="button" onClick={() => { setOpen(false); run(); }}><Icon name={icon} size={19} /><span>{label}</span></button>
          ))}
        </div>
      )}
      {sync.result && <SyncToast result={sync.result} onClose={sync.clearResult} />}
      {settings && <Sheet title="הגדרות" sub="הסיכומים, ההתראות ושאר ההגדרות נמצאים בבוט." narrow onClose={() => setSettings(false)}><AvatarSettings name={name} email={email} /></Sheet>}
    </div>
  );
}
