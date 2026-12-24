import { useState } from "react";
import { chat, planner, waitForJob, type CardAction, type JobResult, type WorkoutDetail } from "../api";
import { plain } from "../format";
import { refreshAll, useApi } from "../hooks/useApi";
import { useNav } from "../nav";
import { sportOf } from "../sports";
import { tg } from "../telegram";
import { Icon } from "./icons";
import { Rich } from "./Rich";
import { Sheet } from "./Sheet";
import { WorkoutEditor } from "./WorkoutEditor";
import { WorkoutFiles } from "./WorkoutFiles";
import { EmptyState, RETRY } from "./ui";
import "./planner.css";

const dayName = (iso: string) => new Date(`${iso}T12:00:00`).toLocaleDateString("he-IL", { weekday: "long", day: "numeric", month: "long" });

/**
 * One planned or proposed workout: put it on the watch for a day, change it,
 * or delete it. Opened from the coach's proposal and from the weekly schedule.
 * `onDone` gets the sentence that says what happened, after the sheet closed.
 */
export function WorkoutSheet({ id, onClose, onDone }: { id: number; onClose(): void; onDone(text: string): void }) {
  const { data, error } = useApi<WorkoutDetail>(`/api/workouts/${id}`, true);
  const nav = useNav();
  const [view, setView] = useState<"show" | "edit" | "delete">("show");
  const [picked, setPicked] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [notice, setNotice] = useState<{ text: string; bad: boolean } | null>(null);

  if (!data) {
    return (
      <Sheet title="האימון" narrow onClose={onClose}>
        {error ? <EmptyState icon="alert" text="האימון לא נטען. ייתכן שהוא כבר נמחק." action={RETRY} /> : <div className="skeleton" style={{ height: 260 }} />}
      </Sheet>
    );
  }

  const draft = data.status === "draft";
  const sent = data.status === "sent";
  const days = data.pick_days;
  const day = picked ?? (days.some((d) => d.date === data.day) ? data.day! : days[0].date);
  const moved = day !== data.day;

  /** Runs one change; the sheet closes when it is over with the workout. */
  const run = async (name: string, start: () => Promise<JobResult>, stay = false): Promise<boolean> => {
    setBusy(name);
    setNotice(null);
    let result: JobResult;
    try {
      result = await start();
    } catch {
      result = { ok: false, message: "הפעולה לא נשלחה. אפשר לנסות שוב." };
    }
    setBusy(null);
    const text = plain(result.message ?? (result.ok ? "בוצע." : "משהו השתבש. אפשר לנסות שוב."));
    if (!result.ok || stay) setNotice({ text, bad: !result.ok });
    if (result.ok) {
      void refreshAll();
      if (!stay) {
        onClose();
        onDone(text);
      }
    }
    return result.ok;
  };
  // A proposal is answered through the chat's own actions, so its card closes in Telegram too.
  const card = (action: CardAction) => async () => waitForJob((await chat.act(action, { workout_id: id, day })).job);
  const send = () => run("send", draft ? card("workout_send") : () => planner("workout_send", { workout_id: id, date: day }));
  const keep = () => run("keep", draft ? card("workout_save") : () => planner("workout_move", { workout_id: id, date: day }));
  const remove = () => run("delete", draft ? card("workout_discard") : () => planner("workout_delete", { workout_id: id }));

  const status = draft ? "הצעה, עוד לא בלו״ז" : `${sent ? "בשעון" : "בלו״ז"}${data.day ? `, ${dayName(data.day)}` : ""}`;

  if (view === "edit") {
    return (
      <Sheet title="עריכת האימון" sub={sent ? "האימון כבר בשעון, והוא יוחלף שם בגרסה החדשה." : undefined} onClose={onClose}>
        {!tg && (
          <button type="button" className="ask-coach" onClick={() => { onClose(); nav.openCoach(`האימון ״${data.name}״${data.day ? `, ${dayName(data.day)}` : ""}`); }}>
            <Icon name="chat" size={19} /><span>לבקש מהמאמן את השינוי<small>למשל: "תקצר אותו לחצי שעה"</small></span><Icon name="chevronLeft" size={18} />
          </button>
        )}
        {notice?.bad && <p className="pl-notice bad" role="alert">{notice.text}</p>}
        <WorkoutEditor
          detail={data} busy={busy !== null} onCancel={() => { setNotice(null); setView("show"); }}
          onSave={async (spec) => { if (await run("edit", () => planner("workout_edit", { workout_id: id, spec }), true)) setView("show"); }}
        />
      </Sheet>
    );
  }

  return (
    <Sheet
      title={data.name} narrow onClose={onClose}
      sub={<span className="icon-inline"><Icon name={sportOf(data.sport).icon} size={17} />{[data.minutes && `כ־${data.minutes} דק׳`, status].filter(Boolean).join(", ")}</span>}
    >
      {notice && <p className={`pl-notice${notice.bad ? " bad" : ""}`} role="status">{notice.text}</p>}
      <div className="workout-text"><Rich text={data.text} /></div>

      <div className="pl-field" role="group" aria-label="באיזה יום">
        <span className="pl-label">באיזה יום?</span>
        <div className="day-picks">
          {["היום", "מחר"].map((label, i) => days[i] && (
            <button key={label} type="button" className={`pl-btn${day === days[i].date ? " selected" : ""}`} aria-pressed={day === days[i].date} onClick={() => setPicked(days[i].date)}>{label}</button>
          ))}
          <select className={`pl-input${days.slice(2).some((d) => d.date === day) ? " selected" : ""}`} aria-label="תאריך אחר" value={days.slice(2).some((d) => d.date === day) ? day : ""} onChange={(e) => e.target.value && setPicked(e.target.value)}>
            <option value="">תאריך אחר</option>
            {days.slice(2).map((d) => <option key={d.date} value={d.date}>{d.label}</option>)}
          </select>
        </div>
      </div>

      {view === "delete" ? (
        <div className="delete-ask">
          <p>{draft ? "לוותר על ההצעה?" : sent ? "למחוק את האימון מהלו״ז וגם מהשעון?" : "למחוק את האימון מהלו״ז?"} אי אפשר לשחזר {draft ? "אותה" : "אותו"}.</p>
          <div className="sheet-actions">
            <button type="button" className="btn danger" disabled={busy !== null} onClick={remove}>{busy === "delete" ? "מוחק…" : "מחיקה"}</button>
            <button type="button" className="btn" disabled={busy !== null} onClick={() => setView("show")}>ביטול</button>
          </div>
        </div>
      ) : (
        <>
          <div className="sheet-actions">
            {data.can_send && !sent && <button type="button" className="btn primary" disabled={busy !== null} onClick={send}><Icon name="watch" size={19} />{busy === "send" ? "שולח…" : "שליחה לשעון"}</button>}
            {(draft || moved) && (
              <button type="button" className={`btn${data.can_send && !sent ? "" : " primary"}`} disabled={busy !== null} onClick={keep}>
                <Icon name="calendar" size={19} />{busy === "keep" ? "שומר…" : draft ? "שמירה בלו״ז" : "העברה ליום הזה"}
              </button>
            )}
          </div>
          <div className="sheet-actions second">
            <button type="button" className="btn" disabled={busy !== null} onClick={() => { setNotice(null); setView("edit"); }}><Icon name="pencil" size={18} />עריכה</button>
            <button type="button" className="btn danger" disabled={busy !== null} onClick={() => setView("delete")}><Icon name="trash" size={18} />מחיקה</button>
            <WorkoutFiles id={id} files={data.files} onError={(text) => setNotice({ text, bad: true })} />
          </div>
        </>
      )}
    </Sheet>
  );
}
