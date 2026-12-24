import { useRef, useState, type ChangeEvent, type PointerEvent } from "react";
import { cropSquare, guessInitials, saveAvatar, useAvatar } from "../avatar";
import { tg } from "../telegram";
import { Icon } from "./icons";
import { Sheet } from "./Sheet";
import "./profile.css";

const NOT_AN_IMAGE = "לא הצלחתי לפתוח את הקובץ. כדאי לנסות תמונה בפורמט JPG או PNG.";

/** What the person's circle shows: their own photo, Telegram's, or initials. */
export function useFace(name: string, email?: string | null): { photo?: string; initials: string; own: boolean } {
  const avatar = useAvatar();
  const user = tg?.initDataUnsafe.user;
  return {
    photo: avatar?.photo ?? user?.photo_url,
    initials: avatar?.initials ?? guessInitials(name || user?.first_name || "", email),
    own: !!avatar?.photo,
  };
}

export function Face({ photo, initials }: { photo?: string; initials: string }) {
  if (photo) return <img src={photo} alt="" referrerPolicy="no-referrer" />;
  return initials ? <bdi dir="ltr">{initials}</bdi> : <Icon name="user" size={20} />;
}

/** In the settings: choosing the profile photo, or the initials shown without one. */
export function AvatarSettings({ name, email }: { name: string; email?: string | null }) {
  const [picked, setPicked] = useState<HTMLImageElement | null>(null);
  const [error, setError] = useState<string | null>(null);
  const file = useRef<HTMLInputElement>(null);
  const face = useFace(name, email);

  const choose = (e: ChangeEvent<HTMLInputElement>) => {
    const chosen = e.target.files?.[0];
    e.target.value = ""; // the same file can be chosen again
    if (!chosen) return;
    setError(null);
    const img = new Image();
    img.onload = () => (img.naturalWidth ? setPicked(img) : setError(NOT_AN_IMAGE));
    img.onerror = () => setError(NOT_AN_IMAGE);
    img.src = URL.createObjectURL(chosen);
  };

  return (
    <div className="avatar-settings">
      <span className="avatar large" aria-hidden="true"><Face {...face} /></span>
      <div className="avatar-actions">
        <button type="button" className="btn" onClick={() => file.current?.click()}><Icon name="user" size={18} />{face.own ? "החלפת התמונה" : "בחירת תמונה"}</button>
        {face.own && (
          <button type="button" className="btn" onClick={() => void saveAvatar({ photo: null }).catch(() => setError("לא הצלחתי להסיר את התמונה."))}>
            <Icon name="trash" size={18} />הסרת התמונה
          </button>
        )}
      </div>
      <Initials key={face.initials} value={face.initials} onError={setError} />
      <p className="sub">ראשי התיבות מופיעים בעיגול כשאין תמונה.</p>
      {error && <p className="profile-error" role="alert">{error}</p>}
      <input ref={file} type="file" accept="image/*" hidden onChange={choose} />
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
