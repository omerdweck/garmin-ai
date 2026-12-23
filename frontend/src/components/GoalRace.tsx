import { useState } from "react";
import { planner } from "../api";
import { clock } from "../charts/healthCharts";
import { plain } from "../format";
import { g } from "../gender";
import { refreshAll } from "../hooks/useApi";
import { useCountUp } from "../hooks/useCountUp";
import { Icon } from "./icons";
import { Sheet } from "./Sheet";
import "./planner.css";

export type Race = {
  name: string; date: string; days_left: number; distance_m: number;
  target_seconds: number | null; predicted_seconds: number | null; gap_seconds: number | null;
};

const DISTANCES = [[5000, "5 ק״מ"], [10000, "10 ק״מ"], [21097, "חצי מרתון"], [42195, "מרתון"]] as const;
const nameOf = (m: number) => DISTANCES.find(([d]) => d === m)?.[1] ?? `${+(m / 1000).toFixed(2)} ק״מ`;

/** The race everything is aimed at: how long is left, and how far the prediction is from the target. */
export function GoalRace({ race }: { race: Race | null }) {
  const [editing, setEditing] = useState(false);
  const count = useCountUp<HTMLDivElement>();
  return (
    <section className="card day-hero race-hero" id="goals-race">
      <div className="hero-body" ref={count}>
        <h2 className="ct"><Icon name="target" size={20} />תחרות היעד</h2>
        {race ? (
          <>
            <p className="verdict">{race.name}</p>
            <p className="say">{nameOf(race.distance_m)}, {new Date(`${race.date}T00:00:00`).toLocaleDateString("he-IL", { weekday: "long", day: "numeric", month: "long", year: "numeric" })}</p>
            <div className="numbers four">
              <Cell label={race.days_left === 1 ? "יום נשאר" : "ימים נשארו"} value={race.days_left > 0 ? String(race.days_left) : race.days_left === 0 ? "היום" : "עבר"} />
              <Cell label="זמן היעד" value={race.target_seconds ? clock(race.target_seconds) : "—"} />
              <Cell label="התחזית של Garmin" value={race.predicted_seconds ? clock(race.predicted_seconds) : "—"} />
              <Cell
                label={race.gap_seconds === null ? "הפער מהיעד" : race.gap_seconds > 0 ? "התחזית איטית מהיעד" : "התחזית מהירה מהיעד"}
                value={race.gap_seconds === null ? "—" : clock(Math.abs(race.gap_seconds))}
              />
            </div>
            {race.predicted_seconds === null && <p className="sub">Garmin חוזה רק 5 ק״מ, 10 ק״מ, חצי מרתון ומרתון, ורק אחרי מספיק ריצות.</p>}
          </>
        ) : (
          <>
            <p className="verdict">לאן {g("אתה מכוון", "את מכוונת", "מכוונים")}?</p>
            <p className="say">תאריך, מרחק וזמן יעד. מכאן יוצגו הימים שנשארו והפער מהתחזית, וגם המאמן יתחשב בזה.</p>
          </>
        )}
        <button type="button" className={`btn${race ? "" : " primary"}`} onClick={() => setEditing(true)}>
          <Icon name={race ? "pencil" : "plus"} size={18} />{race ? "עריכה" : "הוספת תחרות"}
        </button>
      </div>
      <div className="photo" aria-hidden="true"><img src="/athletes/trail-n.jpg" alt="" loading="lazy" style={{ objectPosition: "16% 35%" }} /></div>
      {editing && <RaceForm race={race} onClose={() => setEditing(false)} />}
    </section>
  );
}

function Cell({ label, value }: { label: string; value: string }) {
  return <div className="glass-tile"><div className="big"><bdi className="num">{value}</bdi></div><div className="sub">{label}</div></div>;
}

function RaceForm({ race, onClose }: { race: Race | null; onClose(): void }) {
  const known = race && DISTANCES.some(([d]) => d === race.distance_m);
  const [name, setName] = useState(race?.name ?? "");
  const [date, setDate] = useState(race?.date ?? "");
  const [picked, setPicked] = useState<number | "other">(race ? (known ? race.distance_m : "other") : 10000);
  const [km, setKm] = useState(race && !known ? String(race.distance_m / 1000) : "");
  const [time, setTime] = useState(() => {
    const t = race?.target_seconds;
    return t ? [Math.floor(t / 3600), Math.floor(t / 60) % 60, t % 60].map(String) : ["", "", ""];
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [deleting, setDeleting] = useState(false);

  const run = async (action: "race_save" | "race_delete", body: Record<string, unknown> = {}) => {
    setBusy(true);
    setError(null);
    const result = await planner(action, body);
    setBusy(false);
    if (!result.ok) return setError(plain(result.message ?? "לא הצלחתי לשמור. אפשר לנסות שוב."));
    void refreshAll();
    onClose();
  };
  const save = () => {
    const metres = picked === "other" ? Math.round(Number(km.replace(",", ".")) * 1000) : picked;
    if (!name.trim()) return setError("צריך לתת לתחרות שם.");
    if (!date) return setError("צריך לבחור תאריך.");
    if (!(metres > 0)) return setError("המרחק לא נראה נכון.");
    const parts = time.map((t) => Number(t || 0));
    if (parts.some((t) => !Number.isInteger(t) || t < 0) || parts[1] > 59 || parts[2] > 59) return setError("זמן היעד לא נראה נכון.");
    const target = parts[0] * 3600 + parts[1] * 60 + parts[2];
    void run("race_save", { name: name.trim(), date, distance_m: metres, target_seconds: target || null });
  };

  return (
    <Sheet title={race ? "עריכת התחרות" : "תחרות חדשה"} narrow onClose={onClose}>
      <form className="pl-form" onSubmit={(e) => { e.preventDefault(); save(); }}>
        <label>שם<input className="pl-input" value={name} maxLength={80} placeholder="למשל מרתון תל אביב" onChange={(e) => setName(e.target.value)} /></label>
        <label>תאריך<input className="pl-input" type="date" value={date} onChange={(e) => setDate(e.target.value)} /></label>
        <div className="pl-field" role="group" aria-label="מרחק">
          <span>מרחק</span>
          <span className="pl-chips">
            {DISTANCES.map(([d, label]) => (
              <button key={d} type="button" aria-pressed={picked === d} className={`pl-btn small${picked === d ? " selected" : ""}`} onClick={() => setPicked(d)}>{label}</button>
            ))}
            <button type="button" aria-pressed={picked === "other"} className={`pl-btn small${picked === "other" ? " selected" : ""}`} onClick={() => setPicked("other")}>אחר</button>
          </span>
          {picked === "other" && <input className="pl-input" inputMode="decimal" aria-label="מרחק בקילומטרים" placeholder="בקילומטרים, למשל 15" value={km} onChange={(e) => setKm(e.target.value)} />}
        </div>
        <div className="pl-field" role="group" aria-label="זמן יעד">
          <span>זמן יעד (לא חובה)</span>
          <span className="time-inputs" dir="ltr">
            {["שעות", "דקות", "שניות"].map((label, i) => (
              <input key={label} className="pl-input num" inputMode="numeric" maxLength={2} aria-label={label} placeholder={label} value={time[i]} onChange={(e) => setTime(time.map((t, k) => (k === i ? e.target.value : t)))} />
            ))}
          </span>
        </div>
        {error && <p className="pl-notice bad" role="alert">{error}</p>}
        <div className="pl-inline">
          <button type="submit" className="pl-btn primary" disabled={busy}>{busy ? "שומר…" : "שמירה"}</button>
          {race && (deleting
            ? <button type="button" className="pl-btn danger" disabled={busy} onClick={() => run("race_delete")}>למחוק את התחרות</button>
            : <button type="button" className="pl-btn" disabled={busy} onClick={() => setDeleting(true)}>מחיקה</button>)}
        </div>
      </form>
    </Sheet>
  );
}
