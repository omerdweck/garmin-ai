import { useState } from "react";
import { planner, type ManualData } from "../api";
import { plain } from "../format";
import { refreshAll, useApi } from "../hooks/useApi";
import { Icon } from "./icons";
import { Sheet } from "./Sheet";
import "./planner.css";

const DURATIONS = [20, 30, 45, 60, 90];

/**
 * A workout done without the watch: a button that opens the bot's flow as one
 * form, over the list of the ones entered this way. It lands in the same list
 * as everything Garmin sends; only these can be deleted.
 */
export function ManualEntry() {
  const [open, setOpen] = useState(false);
  return (
    <div id="workouts-manual" className="manual-entry">
      <button type="button" className="btn" onClick={() => setOpen(true)}><Icon name="plus" size={18} />הוספת אימון בלי שעון</button>
      {open && <ManualSheet onClose={() => setOpen(false)} />}
    </div>
  );
}

function ManualSheet({ onClose }: { onClose(): void }) {
  const { data, error } = useApi<ManualData>("/api/manual");
  const [notice, setNotice] = useState<{ text: string; bad: boolean } | null>(null);
  const [deleting, setDeleting] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const [round, setRound] = useState(0);

  const remove = async (id: number) => {
    setBusy(true);
    const result = await planner("manual_delete", { activity_id: id });
    setBusy(false);
    setDeleting(null);
    setNotice({ text: plain(result.message ?? ""), bad: !result.ok });
    void refreshAll();
  };

  return (
    <Sheet title="אימון בלי שעון" sub="אפשר להוסיף אימון עד 3 ימים אחורה." narrow onClose={onClose}>
      {notice && <p className={`pl-notice${notice.bad ? " bad" : ""}`} role="status" style={{ marginBottom: 10 }}>{notice.text}</p>}
      {error && <p className="pl-notice bad">הטופס לא נטען. אפשר לסגור ולנסות שוב.</p>}
      {data && (
        <ManualForm
          key={round} data={data}
          onDone={(text, bad) => {
            setNotice({ text: plain(text ?? ""), bad });
            if (bad) return;
            setRound((r) => r + 1); // an empty form, for the next one
            void refreshAll();
          }}
        />
      )}
      {data && data.recent.length > 0 && (
        <div className="pl-section">
          <h3>הוזנו ידנית</h3>
          <ul className="pl-list">
            {data.recent.map((r) => (
              <li key={r.id}>
                <span>
                  {r.label}, {r.day}, <span className="num">{r.minutes}</span> דק׳
                  {r.distance_m ? <>, <bdi>{r.distance_m >= 1000 ? `${+(r.distance_m / 1000).toFixed(2)} ק״מ` : `${r.distance_m} מ׳`}</bdi></> : null}
                </span>
                {deleting === r.id ? (
                  <span className="pl-inline">
                    <button className="pl-btn small danger" disabled={busy} onClick={() => remove(r.id)}>מחיקה</button>
                    <button className="pl-btn small" disabled={busy} onClick={() => setDeleting(null)}>ביטול</button>
                  </span>
                ) : (
                  <button className="icon-only" aria-label="מחיקת האימון" disabled={busy} onClick={() => setDeleting(r.id)}><Icon name="trash" size={18} /></button>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
    </Sheet>
  );
}

function ManualForm({ data, onDone }: { data: ManualData; onDone(text: string | undefined, bad: boolean): void }) {
  const [type, setType] = useState<string | null>(null);
  const [day, setDay] = useState(0);
  const [minutes, setMinutes] = useState("");
  const [distance, setDistance] = useState("");
  const [effort, setEffort] = useState(data.default_effort);
  const [busy, setBusy] = useState(false);
  const chosen = data.types.find((t) => t.key === type);

  const save = async () => {
    const mins = Math.round(Number(minutes.replace(",", ".")));
    if (!chosen) return onDone("צריך לבחור סוג אימון.", true);
    if (!mins || mins < 1) return onDone("כמה דקות נמשך האימון?", true);
    let distance_m: number | undefined;
    if (chosen.distance && distance.trim()) {
      const value = Number(distance.replace(",", "."));
      if (!(value > 0)) return onDone("המרחק לא נראה נכון.", true);
      distance_m = chosen.swim ? Math.round(value) : Math.round(value * 1000);
    }
    setBusy(true);
    const result = await planner("manual_add", { type: chosen.key, day_offset: day, minutes: mins, distance_m, effort });
    setBusy(false);
    onDone(result.message, !result.ok);
  };

  return (
    <div className="pl-form">
      <div className="pl-field" role="group" aria-label="סוג האימון">
        <span>איזה אימון?</span>
        <span className="pl-chips">
          {data.types.map((t) => (
            <button key={t.key} type="button" className={`pl-btn small${type === t.key ? " selected" : ""}`} onClick={() => setType(t.key)}>
              {t.label}
            </button>
          ))}
        </span>
      </div>
      <div className="pl-field" role="group" aria-label="מתי?">
        <span>מתי?</span>
        <span className="pl-chips">
          {data.days.map((d) => (
            <button key={d.offset} type="button" className={`pl-btn small${day === d.offset ? " selected" : ""}`} onClick={() => setDay(d.offset)}>
              {d.label}
            </button>
          ))}
        </span>
      </div>
      <div className="pl-field" role="group" aria-label="כמה זמן">
        <span>כמה זמן (דקות)?</span>
        <span className="pl-chips">
          {DURATIONS.map((m) => (
            <button key={m} type="button" className={`pl-btn small${minutes === String(m) ? " selected" : ""}`} onClick={() => setMinutes(String(m))}>
              {m}
            </button>
          ))}
        </span>
        <input className="pl-input" inputMode="numeric" aria-label="דקות" placeholder="או להקליד, למשל 50" value={minutes} onChange={(e) => setMinutes(e.target.value)} />
      </div>
      {chosen?.distance && (
        <label>
          {chosen.swim ? "מרחק במטרים (לא חובה)" : "מרחק בק״מ (לא חובה)"}
          <input
            className="pl-input"
            inputMode="decimal"
            placeholder={chosen.swim ? "למשל 1500" : "למשל 5.5"}
            value={distance}
            onChange={(e) => setDistance(e.target.value)}
          />
        </label>
      )}
      <div className="pl-field" role="group" aria-label="כמה קשה היה?">
        <span>כמה קשה היה?</span>
        <span className="pl-chips">
          {data.efforts.map((e) => (
            <button key={e.value} type="button" className={`pl-btn small${effort === e.value ? " selected" : ""}`} onClick={() => setEffort(e.value)}>
              {e.label}
            </button>
          ))}
        </span>
      </div>
      <div className="pl-inline">
        <button className="pl-btn primary" disabled={busy || !type} onClick={save}>{busy ? "שומר…" : "שמירה"}</button>
      </div>
      <p className="cal-line muted">האימון נספר בכושר ובעייפות לפי הערכה: משך × מאמץ. מדדי העומס של Garmin עצמם לא כוללים אותו.</p>
    </div>
  );
}
