import { useEffect, useId, useState } from "react";
import { apiGet, type ExerciseStep, type RepeatStep, type TimedStep, type WorkoutDetail, type WorkoutSpec, type WorkoutStep, type WorkoutTarget } from "../api";
import { Icon } from "./icons";

const KINDS: Record<TimedStep["kind"], string> = { warmup: "חימום", interval: "עבודה", recovery: "התאוששות", rest: "מנוחה", cooldown: "שחרור", other: "אחר" };
const ENDS: Record<string, string> = { time: "זמן", distance: "מרחק", lap_button: "עד לחיצה על Lap" };
const TARGETS: Record<string, string> = {
  none: "ללא יעד", pace: "קצב לק״מ", heart_rate_zone: "אזור דופק", heart_rate: "דופק", power: "הספק (W)", power_ftp_pct: "אחוז FTP", cadence: "Cadence",
};
const TARGET_START: Record<string, WorkoutTarget> = {
  none: { type: "none" }, heart_rate_zone: { type: "heart_rate_zone", zone: 2 }, pace: { type: "pace", low: 330, high: 360 },
  heart_rate: { type: "heart_rate", low: 130, high: 145 }, power: { type: "power", low: 150, high: 180 },
  power_ftp_pct: { type: "power_ftp_pct", low: 70, high: 80 }, cadence: { type: "cadence", low: 80, high: 90 },
};

// Pace is stored per km in every sport; swimmers think in 100 m.
const SWIM_PACE_START: WorkoutTarget = { type: "pace", low: 1050, high: 1150 };

const clock = (s: number) => `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, "0")}`;
/** "5:30" or "5" (minutes). NaN when it is neither. */
function seconds(text: string): number {
  const m = /^\s*(\d{1,3})(?::([0-5]?\d))?\s*$/.exec(text);
  return m ? Number(m[1]) * 60 + Number(m[2] ?? 0) : NaN;
}
const number = (text: string) => (text.trim() ? Number(text.replace(",", ".")) : NaN);

/** An input that keeps what was typed; the step gets NaN while it makes no sense, and saving names it. */
function Value({ label, value, time, optional, onChange }: { label: string; value: number | null | undefined; time?: boolean; optional?: boolean; onChange(v: number | null): void }) {
  const [text, setText] = useState(value == null || Number.isNaN(value) ? "" : time ? clock(value) : String(value));
  const bad = value != null && Number.isNaN(value);
  return (
    <label className="ed-value">
      <span>{label}</span>
      <input
        className="pl-input num" dir="ltr" inputMode={time ? "text" : "decimal"} value={text} aria-invalid={bad} placeholder={time ? "5:00" : undefined}
        onChange={(e) => {
          setText(e.target.value);
          onChange(optional && !e.target.value.trim() ? null : time ? seconds(e.target.value) : number(e.target.value));
        }}
      />
    </label>
  );
}

function Pick({ label, value, options, onChange }: { label: string; value: string; options: [string, string][]; onChange(v: string): void }) {
  return (
    <label className="ed-value">
      <span>{label}</span>
      <select className="pl-input" value={value} onChange={(e) => onChange(e.target.value)}>
        {options.map(([key, text]) => <option key={key} value={key}>{text}</option>)}
      </select>
    </label>
  );
}

function Timed({ step, detail, onChange }: { step: TimedStep; detail: WorkoutDetail; onChange(s: TimedStep): void }) {
  const target = step.target ?? { type: "none" };
  const aim = (changes: Partial<WorkoutTarget>) => onChange({ ...step, target: { ...target, ...changes } });
  const pace = target.type === "pace";
  const swim = detail.sport === "swimming";
  const per = pace && swim ? 10 : 1;
  const shown = (v: number | null | undefined) => (v == null ? v : v / per);
  const stored = (v: number | null) => (v == null ? v : v * per);
  return (
    <>
      <Pick label="סוג" value={step.kind} options={Object.entries(KINDS)} onChange={(kind) => onChange({ ...step, kind: kind as TimedStep["kind"] })} />
      <Pick
        label="עד" value={step.end} options={detail.ends.map((e) => [e, ENDS[e] ?? e])}
        onChange={(end) => onChange({ ...step, end: end as TimedStep["end"], seconds: end === "time" ? step.seconds ?? 300 : null, meters: end === "distance" ? step.meters ?? 1000 : null })}
      />
      {step.end === "time" && <Value key="s" time label="דקות" value={step.seconds} onChange={(v) => onChange({ ...step, seconds: v })} />}
      {step.end === "distance" && <Value key="m" label="מטרים" value={step.meters} onChange={(v) => onChange({ ...step, meters: v })} />}
      {detail.targets.length > 1 && <Pick label="יעד" value={target.type} options={detail.targets.map((t) => [t, swim && t === "pace" ? "קצב ל־100 מ׳" : TARGETS[t] ?? t])} onChange={(t) => onChange({ ...step, target: swim && t === "pace" ? SWIM_PACE_START : TARGET_START[t] ?? { type: t } })} />}
      {target.type === "heart_rate_zone" && <Pick label="אזור" value={String(target.zone ?? 2)} options={[1, 2, 3, 4, 5].map((z) => [String(z), String(z)])} onChange={(z) => aim({ zone: Number(z) })} />}
      {target.type !== "none" && target.type !== "heart_rate_zone" && (
        <>
          <Value key={`l${target.type}`} time={pace} label={pace ? "מהיר" : "מ־"} value={shown(target.low)} onChange={(low) => aim({ low: stored(low) })} />
          <Value key={`h${target.type}`} time={pace} label={pace ? "איטי" : "עד"} value={shown(target.high)} onChange={(high) => aim({ high: stored(high) })} />
        </>
      )}
    </>
  );
}

/** The name must be one Garmin knows, so it is searched, not free text. */
function Exercise({ step, onChange }: { step: ExerciseStep; onChange(s: ExerciseStep): void }) {
  const list = useId();
  const [names, setNames] = useState<string[]>([]);
  useEffect(() => {
    if (step.exercise.trim().length < 2) return;
    let live = true;
    const timer = window.setTimeout(() => {
      apiGet<{ names: string[] }>(`/api/exercises?q=${encodeURIComponent(step.exercise.trim().slice(0, 60))}`).then((r) => live && setNames(r.names)).catch(() => {});
    }, 250);
    return () => { live = false; window.clearTimeout(timer); };
  }, [step.exercise]);
  const timed = step.seconds != null;
  return (
    <>
      <label className="ed-value wide">
        <span>תרגיל (באנגלית)</span>
        <input className="pl-input" dir="ltr" list={list} maxLength={60} value={step.exercise} onChange={(e) => onChange({ ...step, exercise: e.target.value })} />
        <datalist id={list}>{names.map((n) => <option key={n} value={n} />)}</datalist>
      </label>
      <Value label="סטים" value={step.sets} onChange={(v) => onChange({ ...step, sets: v ?? NaN })} />
      <Pick label="לפי" value={timed ? "time" : "reps"} options={[["reps", "חזרות"], ["time", "זמן"]]} onChange={(v) => onChange(v === "time" ? { ...step, reps: null, seconds: 45 } : { ...step, reps: 10, seconds: null })} />
      {timed
        ? <Value key="t" time label="דקות" value={step.seconds} onChange={(v) => onChange({ ...step, seconds: v })} />
        : <Value key="r" label="חזרות" value={step.reps} onChange={(v) => onChange({ ...step, reps: v })} />}
      <Value optional label="ק״ג" value={step.weight_kg} onChange={(v) => onChange({ ...step, weight_kg: v })} />
      <Value time label="מנוחה" value={step.rest_seconds} onChange={(v) => onChange({ ...step, rest_seconds: v ?? NaN })} />
    </>
  );
}

// Every step gets a key of its own, so removing one doesn't hand its half-typed text to the next.
type Row = { key: number; step: WorkoutStep; inner?: Row[] };
let keys = 0;
const rows = (steps: WorkoutStep[]): Row[] => steps.map((step) => ({ key: keys++, step, inner: step.kind === "repeat" ? rows(step.steps) : undefined }));
const steps = (list: Row[]): WorkoutStep[] => list.map(({ step, inner }) => (step.kind === "repeat" ? { ...step, steps: steps(inner ?? []) } : step));

function Steps({ list, detail, nested, onChange }: { list: Row[]; detail: WorkoutDetail; nested?: boolean; onChange(list: Row[]): void }) {
  const set = (i: number, row: Row) => onChange(list.map((r, k) => (k === i ? row : r)));
  const move = (i: number) => onChange(list.map((r, k) => (k === i - 1 ? list[i] : k === i ? list[i - 1] : r)));
  const add = (step: WorkoutStep) => onChange([...list, ...rows([step])]);
  const timed: TimedStep = { kind: "interval", end: "time", seconds: 300, target: { type: "none" } };
  const strength = detail.sport === "strength";
  return (
    <>
      <ol className={`ed-steps${nested ? " nested" : ""}`}>
        {list.map((row, i) => (
          <li key={row.key} className="glass-tile">
            <div className="ed-fields">
              {row.step.kind === "repeat" ? <Value label="כמה פעמים" value={row.step.times} onChange={(v) => set(i, { ...row, step: { ...(row.step as RepeatStep), times: v ?? NaN } })} />
                : row.step.kind === "exercise" ? <Exercise step={row.step} onChange={(step) => set(i, { ...row, step })} />
                  : <Timed step={row.step} detail={detail} onChange={(step) => set(i, { ...row, step })} />}
              <span className="ed-tools">
                {i > 0 && <button type="button" aria-label={`הזזת שלב ${i + 1} למעלה`} onClick={() => move(i)}><Icon name="chevronDown" size={18} /></button>}
                {list.length > 1 && <button type="button" className="remove" aria-label={`הסרת שלב ${i + 1}`} onClick={() => onChange(list.filter((_, k) => k !== i))}><Icon name="trash" size={18} /></button>}
              </span>
            </div>
            {row.step.kind === "repeat" && <Steps nested list={row.inner ?? []} detail={detail} onChange={(inner) => set(i, { ...row, inner })} />}
          </li>
        ))}
      </ol>
      <div className="ed-add">
        {strength && !nested && <button type="button" className="pl-btn" onClick={() => add({ kind: "exercise", exercise: "", sets: 3, reps: 10, rest_seconds: 90 })}><Icon name="plus" size={17} />תרגיל</button>}
        <button type="button" className="pl-btn" onClick={() => add(timed)}><Icon name="plus" size={17} />שלב</button>
        {!nested && !strength && <button type="button" className="pl-btn" onClick={() => add({ kind: "repeat", times: 4, steps: [timed, { ...timed, kind: "recovery", seconds: 120 }] })}><Icon name="plus" size={17} />סדרת חזרות</button>}
      </div>
    </>
  );
}

/** Something typed that isn't a number, or an exercise with no name. The server checks the rest. */
function broken(list: WorkoutStep[]): boolean {
  return list.some((s) => {
    if (s.kind === "repeat") return Number.isNaN(s.times) || !s.steps.length || broken(s.steps);
    if (s.kind === "exercise") return !s.exercise.trim() || [s.sets, s.reps, s.seconds, s.weight_kg, s.rest_seconds].some((v) => Number.isNaN(v));
    return [s.seconds, s.meters, s.target?.low, s.target?.high].some((v) => Number.isNaN(v));
  });
}

export function WorkoutEditor({ detail, busy, onSave, onCancel }: { detail: WorkoutDetail; busy: boolean; onSave(spec: WorkoutSpec): void; onCancel(): void }) {
  const [name, setName] = useState(detail.spec.name);
  const [list, setList] = useState(() => rows(detail.spec.steps));
  const [error, setError] = useState<string | null>(null);
  const save = () => {
    const edited = steps(list);
    if (!name.trim()) return setError("צריך לתת לאימון שם.");
    if (broken(edited)) return setError("יש שדה ריק או לא תקין. זמן כותבים כמו 5:30, וכל תרגיל צריך שם.");
    setError(null);
    onSave({ ...detail.spec, name: name.trim(), steps: edited });
  };
  return (
    <form className="pl-form" onSubmit={(e) => { e.preventDefault(); save(); }}>
      <label>שם האימון<input className="pl-input" value={name} maxLength={60} onChange={(e) => setName(e.target.value)} /></label>
      <Steps list={list} detail={detail} onChange={setList} />
      {error && <p className="pl-notice bad" role="alert">{error}</p>}
      <div className="sheet-actions">
        <button type="submit" className="btn primary" disabled={busy}>{busy ? "שומר…" : "שמירת השינויים"}</button>
        <button type="button" className="btn" disabled={busy} onClick={onCancel}>ביטול</button>
      </div>
    </form>
  );
}
