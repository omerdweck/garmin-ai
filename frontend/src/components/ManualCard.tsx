import { useState } from "react";
import { planner, type ManualData } from "../api";
import { refreshAll, useApi } from "../hooks/useApi";
import { Card } from "./ui";
import "./planner.css";

const DURATIONS = [20, 30, 45, 60, 90];

/**
 * A workout done without the watch - the bot's ➕ flow as one form. It lands
 * in the same list as everything Garmin sends; only these can be deleted here.
 */
export function ManualCard() {
  const { data } = useApi<ManualData>("/api/manual");
  const [form, setForm] = useState(false);
  const [notice, setNotice] = useState<{ text: string; bad: boolean } | null>(null);
  const [deleting, setDeleting] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);

  const remove = async (id: number) => {
    setBusy(true);
    const result = await planner("manual_delete", { activity_id: id });
    setBusy(false);
    setDeleting(null);
    setNotice({ text: result.message ?? "", bad: !result.ok });
    void refreshAll();
  };

  return (
    <Card id="workouts-manual" title="אימון בלי שעון" caption="שכחת את השעון? אפשר להוסיף אימון ידנית, עד 3 ימים אחורה.">
      {notice && <p className={`pl-notice${notice.bad ? " bad" : ""}`} role="status" style={{ marginBottom: 10 }}>{notice.text}</p>}
      {form && data ? (
        <ManualForm
          data={data}
          onClose={(text, bad) => {
            if (text) setNotice({ text, bad: !!bad });
            if (!bad) setForm(false);
            if (text && !bad) void refreshAll();
          }}
        />
      ) : (
        <button className="pl-btn primary" disabled={!data} onClick={() => { setNotice(null); setForm(true); }}>➕ הוספת אימון</button>
      )}
      {data && data.recent.length > 0 && (
        <div className="pl-section">
          <h3>הוזנו ידנית</h3>
          <ul className="pl-list">
            {data.recent.map((r) => (
              <li key={r.id}>
                <span>
                  {r.label} · {r.day} · {r.minutes} דק'
                  {r.distance_m ? ` · ${r.distance_m >= 1000 ? `${+(r.distance_m / 1000).toFixed(2)} ק"מ` : `${r.distance_m} מ'`}` : ""}
                </span>
                {deleting === r.id ? (
                  <span className="pl-inline">
                    <button className="pl-btn small danger" disabled={busy} onClick={() => remove(r.id)}>מחק</button>
                    <button className="pl-btn small" disabled={busy} onClick={() => setDeleting(null)}>ביטול</button>
                  </span>
                ) : (
                  <button aria-label="מחק את האימון" disabled={busy} onClick={() => setDeleting(r.id)}>🗑</button>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
    </Card>
  );
}

function ManualForm({ data, onClose }: { data: ManualData; onClose: (text?: string, bad?: boolean) => void }) {
  const [type, setType] = useState<string | null>(null);
  const [day, setDay] = useState(0);
  const [minutes, setMinutes] = useState("");
  const [distance, setDistance] = useState("");
  const [effort, setEffort] = useState(data.default_effort);
  const [busy, setBusy] = useState(false);
  const chosen = data.types.find((t) => t.key === type);

  const save = async () => {
    const mins = Math.round(Number(minutes.replace(",", ".")));
    if (!chosen) return onClose("צריך לבחור סוג אימון.", true);
    if (!mins || mins < 1) return onClose("כמה דקות נמשך האימון?", true);
    let distance_m: number | undefined;
    if (chosen.distance && distance.trim()) {
      const value = Number(distance.replace(",", "."));
      if (!(value > 0)) return onClose("המרחק לא נראה נכון.", true);
      distance_m = chosen.swim ? Math.round(value) : Math.round(value * 1000);
    }
    setBusy(true);
    const result = await planner("manual_add", { type: chosen.key, day_offset: day, minutes: mins, distance_m, effort });
    setBusy(false);
    onClose(result.message, !result.ok);
  };

  return (
    <div className="pl-form">
      <div className="pl-field" role="group" aria-label="מה עשית?">
        <span>מה עשית?</span>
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
          {chosen.swim ? "מרחק במטרים (לא חובה)" : 'מרחק בק"מ (לא חובה)'}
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
        <button className="pl-btn primary" disabled={busy || !type} onClick={save}>{busy ? "⏳ שומר…" : "💾 שמירה"}</button>
        <button className="pl-btn" disabled={busy} onClick={() => onClose()}>ביטול</button>
      </div>
      <p className="cal-line muted">האימון נספר בכושר ובעייפות לפי הערכה: משך × מאמץ. מדדי העומס של Garmin עצמם לא כוללים אותו.</p>
    </div>
  );
}
