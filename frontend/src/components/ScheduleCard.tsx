import { useState } from "react";
import { plain } from "../format";
import { iconOfEmoji } from "../sports";
import { Icon } from "./icons";
import { planner, type PlannedItem, type PickDay, type Schedule, type ScheduleDay } from "../api";
import { useApi, refreshAll } from "../hooks/useApi";
import { useNav } from "../nav";
import { tg } from "../telegram";
import { Card, EmptyState, RETRY } from "./ui";
import "./planner.css";
import { WorkoutFiles } from "./WorkoutFiles";

/**
 * The training week, Sunday to Saturday - the bot's calendar screen. What was done,
 * what is planned (saved, or already on the watch), and the old weekly
 * template where one is still active. A planned workout opens its actions.
 */
export function ScheduleCard() {
  const [offset, setOffset] = useState(0);
  const { data, error } = useApi<Schedule>(`/api/schedule?offset=${offset}`);
  const [open, setOpen] = useState<number | null>(null);
  const [notice, setNotice] = useState<{ text: string; bad: boolean } | null>(null);
  const nav = useNav();

  const done = (text: string, bad: boolean) => {
    setNotice({ text: plain(text), bad });
    if (!bad) setOpen(null);
    void refreshAll();
  };

  const range = data ? `${data.days[0].short}–${data.days[6].short}` : "";
  const title = offset === 0 ? "השבוע" : offset === -1 ? "שבוע שעבר" : offset === 1 ? "שבוע הבא" : range;

  return (
    <Card id="workouts-schedule" title="השבוע באימונים" icon="calendar" caption="לחיצה על אימון מתוכנן פותחת אפשרויות.">
      <div className="pl-nav">
        <button className="pl-btn small" disabled={!data?.can_prev} onClick={() => setOffset(offset - 1)} aria-label="שבוע קודם"><Icon name="chevronRight" size={18} /></button>
        <span>{title}{range && title !== range ? ` · ${range}` : ""}</span>
        <button className="pl-btn small" disabled={!data?.can_next} onClick={() => setOffset(offset + 1)} aria-label="שבוע הבא"><Icon name="chevronLeft" size={18} /></button>
      </div>
      {notice && <p className={`pl-notice${notice.bad ? " bad" : ""}`} role="status">{notice.text}</p>}
      {error ? (
        <EmptyState icon="alert" text="הלו״ז לא נטען." action={RETRY} />
      ) : !data ? (
        <div className="skeleton" style={{ height: 260, borderRadius: 14 }} />
      ) : (
        <div className="pl-days" style={{ marginTop: notice ? 10 : 0 }}>
          {data.days.map((d) => (
            <Day key={d.date} day={d} pick={data.pick_days} open={open} setOpen={setOpen} onDone={done} />
          ))}
        </div>
      )}
      <div className="pl-actions" style={{ marginTop: 10 }}>
        {/* In Telegram the chat is the bot itself; on the website it's the coach tab. */}
        {!tg && <button className="pl-btn" onClick={() => nav.openTab("chat")}>בניית שבוע עם המאמן</button>}
        {offset !== 0 && <button className="pl-btn" onClick={() => setOffset(0)}>חזרה לשבוע הזה</button>}
      </div>
    </Card>
  );
}

function Day({ day, pick, open, setOpen, onDone }: {
  day: ScheduleDay;
  pick: PickDay[];
  open: number | null;
  setOpen: (id: number | null) => void;
  onDone: (text: string, bad: boolean) => void;
}) {
  const empty = !day.done.length && !day.planned.length && !day.template.length;
  return (
    <div className={`pl-day${day.is_today ? " today" : ""}${day.is_past ? " past" : ""}`}>
      <h3>
        {day.name} <small>{day.short}{day.is_today ? " · היום" : ""}</small>
      </h3>
      <ul className="pl-items">
        {day.planned.map((p) => (
          <li key={`p${p.id}`}>
            <Planned item={p} pick={pick} open={open === p.id} toggle={() => setOpen(open === p.id ? null : p.id)} onDone={onDone} />
          </li>
        ))}
        {day.done.map((a) => (
          <li key={`a${a.id}`}>
            <span className="icon-inline"><Icon name="check" size={16} stroke={2.4} />{a.label}</span>
            <span className="pl-tag">{[a.km && `${a.km} ק״מ`, a.minutes && `${a.minutes} דק׳`, a.manual && "ידני"].filter(Boolean).join(", ")}</span>
          </li>
        ))}
        {day.template.map((t, i) => (
          <li key={`t${i}`} className="muted">{t.label} {t.title}</li>
        ))}
        {empty && <li className="muted icon-inline"><Icon name="rest" size={16} />מנוחה</li>}
      </ul>
    </div>
  );
}

function Planned({ item, pick, open, toggle, onDone }: {
  item: PlannedItem;
  pick: PickDay[];
  open: boolean;
  toggle: () => void;
  onDone: (text: string, bad: boolean) => void;
}) {
  const [busy, setBusy] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);

  const run = async (action: "workout_move" | "workout_send" | "workout_delete", extra: Record<string, unknown> = {}) => {
    setBusy(true);
    const result = await planner(action, { workout_id: item.id, ...extra });
    setBusy(false);
    setConfirmDelete(false);
    onDone(result.message ?? (result.ok ? "בוצע." : "משהו השתבש."), !result.ok);
  };

  const status =
    item.state === "done" ? "בוצע" : item.state === "missed" ? "לא בוצע" : item.on_watch ? "בשעון" : "שמור";
  const icon = <Icon name={item.state === "done" ? "check" : iconOfEmoji(item.emoji)} size={17} />;
  const actionable = item.state === "planned";

  return (
    <div className="pl-planned">
      {actionable ? (
        <button className="pl-open" onClick={toggle} aria-expanded={open}>
          <span className="icon-inline">{icon}<b>{item.name}</b></span><span className="pl-tag">{status}</span>
        </button>
      ) : (
        <span><span className="icon-inline">{icon}{item.name}</span> <span className="pl-tag">{status}</span></span>
      )}
      {open && actionable && (
        <div className="pl-actions">
          {item.can_send && (
            <button className="pl-btn small primary" disabled={busy} onClick={() => run("workout_send")}>שליחה לשעון</button>
          )}
          <select
            aria-label="העברה ליום אחר"
            disabled={busy}
            value=""
            onChange={(e) => e.target.value && run("workout_move", { date: e.target.value })}
          >
            <option value="">העברה ליום…</option>
            {pick.map((d) => <option key={d.date} value={d.date}>{d.label}</option>)}
          </select>
          {confirmDelete ? (
            <>
              <button className="pl-btn small danger" disabled={busy} onClick={() => run("workout_delete")}>
                {item.on_watch ? "למחוק גם מהשעון" : "למחוק"}
              </button>
              <button className="pl-btn small" disabled={busy} onClick={() => setConfirmDelete(false)}>ביטול</button>
            </>
          ) : (
            <button className="pl-btn small danger" disabled={busy} onClick={() => setConfirmDelete(true)}>מחיקה</button>
          )}
          <WorkoutFiles id={item.id} files={item.files} onError={(text) => onDone(text, true)} />
          {busy && <span className="pl-tag">רגע…</span>}
        </div>
      )}
    </div>
  );
}
