import { useEffect, useRef, useState, type ChangeEvent, type PointerEvent } from "react";
import { cropSquare, guessInitials, saveAvatar, useAvatar } from "../avatar";
import { useSync } from "../hooks/useSync";
import { hapticSelect, tg } from "../telegram";
import { Icon, type IconName } from "./icons";
import { Sheet } from "./Sheet";
import "./profile.css";

export type AccountActions = {
  /** Website only: Telegram has its own settings, and nothing to log out of. */
  onLogout?: () => void;
  onTelegram?: () => void;
  onSettings?: () => void;
  onAdmin?: () => void;
};

const NOT_AN_IMAGE = "לא הצלחתי לפתוח את הקובץ. כדאי לנסות תמונה בפורמט JPG או PNG.";

/** The person's circle beside the bell, and the small menu behind it. */
export function Profile({ name, email, ...account }: { name: string; email?: string | null } & AccountActions) {
  const [open, setOpen] = useState(false);
  const [picked, setPicked] = useState<HTMLImageElement | null>(null);
  const [error, setError] = useState<string | null>(null);
  const box = useRef<HTMLDivElement>(null);
  const button = useRef<HTMLButtonElement>(null);
  const file = useRef<HTMLInputElement>(null);
  const avatar = useAvatar();
  const sync = useSync();

  const user = tg?.initDataUnsafe.user;
  const photo = avatar?.photo ?? user?.photo_url;
  const initials = avatar?.initials ?? guessInitials(name || user?.first_name || "", email);

  useEffect(() => {
    if (!open) return;
    const outside = (e: Event) => !box.current?.contains(e.target as Node) && setOpen(false);
    document.addEventListener("pointerdown", outside);
    box.current?.querySelector<HTMLElement>(".profile-menu button")?.focus({ preventScroll: true });
    return () => document.removeEventListener("pointerdown", outside);
  }, [open]);

  const choose = (e: ChangeEvent<HTMLInputElement>) => {
    const chosen = e.target.files?.[0];
    e.target.value = ""; // the same file can be chosen again
    if (!chosen) return;
    setError(null);
    const img = new Image();
    img.onload = () => {
      if (!img.naturalWidth) return setError(NOT_AN_IMAGE);
      setPicked(img);
      setOpen(false);
    };
    img.onerror = () => setError(NOT_AN_IMAGE);
    img.src = URL.createObjectURL(chosen);
  };

  const rows: [IconName, string, (() => void) | undefined][] = [
    ["gear", "הגדרות", account.onSettings],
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
        {photo ? <img src={photo} alt="" referrerPolicy="no-referrer" /> : initials ? <bdi dir="ltr">{initials}</bdi> : <Icon name="user" size={20} />}
        {sync.stale && !sync.syncing && <span className="avatar-stale" aria-hidden="true" />}
      </button>
      <input ref={file} type="file" accept="image/*" hidden onChange={choose} />

      {open && (
        <div className="profile-menu" role="dialog" aria-label="הפרופיל שלי">
          {(name || email) && <p className="profile-who"><b>{name || email}</b>{name && email && <bdi dir="ltr">{email}</bdi>}</p>}
          <button type="button" onClick={() => file.current?.click()}>
            <Icon name="user" size={19} /><span>{avatar?.photo ? "החלפת התמונה" : "בחירת תמונה"}</span>
          </button>
          {avatar?.photo
            ? <button type="button" onClick={() => void saveAvatar({ photo: null }).catch(() => setError("לא הצלחתי להסיר את התמונה."))}><Icon name="trash" size={19} /><span>הסרת התמונה</span></button>
            : !user?.photo_url && <Initials value={initials} onError={setError} />}
          <button type="button" onClick={sync.sync} disabled={!sync.linked || sync.syncing}>
            <Icon name="sync" size={19} /><span>סנכרון<small className={sync.stale ? "stale" : undefined} role="status">{sync.text}</small></span>
          </button>
          {rows.map(([icon, label, run]) => run && (
            <button key={label} type="button" onClick={() => { setOpen(false); run(); }}><Icon name={icon} size={19} /><span>{label}</span></button>
          ))}
          {error && <p className="profile-error" role="alert">{error}</p>}
        </div>
      )}
      {picked && <Crop img={picked} onClose={() => { URL.revokeObjectURL(picked.src); setPicked(null); }} />}
    </div>
  );
}

function Initials({ value, onError }: { value: string; onError(text: string | null): void }) {
  const [text, setText] = useState(value);
  const clean = text.replace(/[^a-z]/gi, "").toUpperCase();
  return (
    <form
      className="profile-initials"
      onSubmit={(e) => {
        e.preventDefault();
        onError(null);
        saveAvatar({ initials: clean }).catch(() => onError("לא הצלחתי לשמור את ראשי התיבות."));
      }}
    >
      <label htmlFor="profile-initials">ראשי תיבות באנגלית</label>
      <input id="profile-initials" dir="ltr" value={text} maxLength={3} autoComplete="off" onChange={(e) => setText(e.target.value)} />
      <button type="submit" disabled={!clean || clean === value}>שמירה</button>
    </form>
  );
}

const FRAME = 260;

/** Drag and zoom until the face is in the circle. */
function Crop({ img, onClose }: { img: HTMLImageElement; onClose(): void }) {
  const cover = FRAME / Math.min(img.naturalWidth, img.naturalHeight);
  const [view, setView] = useState({ zoom: 1, x: (FRAME - img.naturalWidth * cover) / 2, y: (FRAME - img.naturalHeight * cover) / 2 });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const grab = useRef<{ x: number; y: number } | null>(null);
  const scale = cover * view.zoom;

  /** Never past the photo's edge. */
  const place = (zoom: number, x: number, y: number) => {
    const s = cover * zoom;
    const fit = (at: number, size: number) => Math.min(0, Math.max(FRAME - size * s, at));
    setView({ zoom, x: fit(x, img.naturalWidth), y: fit(y, img.naturalHeight) });
  };
  const zoomTo = (zoom: number) => {
    // Around the middle of the circle, not the photo's corner.
    const by = zoom / view.zoom;
    place(zoom, FRAME / 2 - (FRAME / 2 - view.x) * by, FRAME / 2 - (FRAME / 2 - view.y) * by);
  };
  const move = (e: PointerEvent) => {
    if (!grab.current) return;
    place(view.zoom, e.clientX - grab.current.x, e.clientY - grab.current.y);
  };
  const save = async () => {
    setBusy(true);
    setError(null);
    try {
      await saveAvatar({ photo: cropSquare(img, -view.x / scale, -view.y / scale, FRAME / scale) });
      onClose();
    } catch {
      setBusy(false);
      setError("לא הצלחתי לשמור את התמונה. אפשר לנסות שוב.");
    }
  };

  return (
    <Sheet title="תמונת הפרופיל" sub="גוררים כדי למקם, ומגדילים עם הסרגל." narrow onClose={onClose}>
      <div
        className="crop" dir="ltr" style={{ width: FRAME, height: FRAME }}
        onPointerDown={(e) => { e.currentTarget.setPointerCapture(e.pointerId); grab.current = { x: e.clientX - view.x, y: e.clientY - view.y }; }}
        onPointerMove={move}
        onPointerUp={() => (grab.current = null)}
        onPointerCancel={() => (grab.current = null)}
      >
        <img src={img.src} alt="" draggable={false} style={{ width: img.naturalWidth * scale, height: img.naturalHeight * scale, transform: `translate(${view.x}px, ${view.y}px)` }} />
      </div>
      <label className="crop-zoom">הגדלה<input type="range" min={1} max={4} step={0.02} value={view.zoom} onChange={(e) => zoomTo(Number(e.target.value))} /></label>
      {error && <p className="profile-error" role="alert">{error}</p>}
      <div className="sheet-actions">
        <button type="button" className="btn primary" disabled={busy} onClick={save}>{busy ? "שומר…" : "שמירה"}</button>
        <button type="button" className="btn" disabled={busy} onClick={onClose}>ביטול</button>
      </div>
    </Sheet>
  );
}
