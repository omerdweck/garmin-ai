import { useState } from "react";
import { iconOfEmoji } from "../sports";
import { Icon } from "./icons";
import { chat, LoggedOutError, type BuilderOptions, type BuildRequest } from "../api";

/**
 * "אימון חדש עם המאמן" on the website - the bot's builder as one small
 * form: sport, by time or distance, how much, focus, and optionally a day.
 * The request goes to the coach like a typed question; the built workout
 * comes back as an ordinary card in the chat (and in Telegram).
 */
export function WorkoutBuilder({ disabled, onBuild, onLoggedOut }: {
  disabled: boolean;
  onBuild(summary: string, request: BuildRequest): void;
  onLoggedOut(): void;
}) {
  const [open, setOpen] = useState(false);
  const [options, setOptions] = useState<BuilderOptions | null>(null);
  const [failed, setFailed] = useState(false);
  const [sport, setSport] = useState("");
  const [mode, setMode] = useState<"t" | "d">("t");
  const [minutes, setMinutes] = useState(45);
  const [distance, setDistance] = useState("");
  const [focus, setFocus] = useState("");
  const [day, setDay] = useState("");

  async function show() {
    setOpen(true);
    if (options) return;
    try {
      const loaded = await chat.builder();
      setOptions(loaded);
      pick(loaded.sports[0].key, loaded);
    } catch (err) {
      if (err instanceof LoggedOutError) return onLoggedOut();
      setFailed(true);
    }
  }

  function pick(key: string, from = options) {
    const s = from?.sports.find((x) => x.key === key);
    if (!s) return;
    setSport(key);
    setFocus(s.focus[0]?.key ?? "");
    setMode("t");
    setDistance("");
  }

  if (!open) {
    return (
      <button className="card-action builder-open" disabled={disabled} onClick={show}>
        <Icon name="plus" size={18} />אימון חדש עם המאמן
      </button>
    );
  }

  const current = options?.sports.find((s) => s.key === sport);
  const isSwim = sport === "swimming";
  // Distance is typed in km (metres for a swim) and travels in metres.
  const metres = distance ? Math.round(Number(distance.replace(",", ".")) * (isSwim ? 1 : 1000)) : NaN;
  const range = current?.distance;
  const amountOk =
    mode === "t"
      ? !!options && minutes >= options.minutes.min && minutes <= options.minutes.max
      : !!range && Number.isFinite(metres) && metres >= range.min && metres <= range.max;

  function submit() {
    if (!current || !amountOk || disabled) return;
    const amount = mode === "t" ? minutes : metres;
    const size = mode === "t" ? `${minutes} דק׳` : isSwim ? `${metres.toLocaleString("he-IL")} מ׳` : `${metres / 1000} ק״מ`;
    const focusLabel = current.focus.find((f) => f.key === focus)?.label ?? "";
    const dayLabel = options?.days.find((d) => d.date === day)?.label;
    const summary = `אימון חדש: ${[current.label, size, focusLabel, dayLabel].filter(Boolean).join(", ")}`;
    onBuild(summary, { sport, mode, amount, focus, ...(day ? { day } : {}) });
    setOpen(false);
  }

  return (
    <article className="card proposal builder">
      <h3 className="card-title">אימון חדש עם המאמן</h3>
      {failed && <p className="proposal-note">לא הצלחתי לטעון את האפשרויות. אפשר לנסות שוב בעוד רגע.</p>}
      {!options && !failed && <div className="skeleton" style={{ height: 120 }} />}
      {options && current && (
        <form onSubmit={(e) => { e.preventDefault(); submit(); }}>
          <div className="builder-chips" role="radiogroup" aria-label="ענף">
            {options.sports.map((s) => (
              <button type="button" key={s.key} role="radio" aria-checked={s.key === sport}
                className={`card-action ${s.key === sport ? "primary" : ""}`} onClick={() => pick(s.key)}>
                <Icon name={iconOfEmoji(s.emoji)} size={18} />{s.label}
              </button>
            ))}
          </div>

          {current.distance && (
            <div className="builder-chips" role="radiogroup" aria-label="לפי">
              <button type="button" role="radio" aria-checked={mode === "t"}
                className={`card-action ${mode === "t" ? "primary" : ""}`} onClick={() => setMode("t")}>לפי זמן</button>
              <button type="button" role="radio" aria-checked={mode === "d"}
                className={`card-action ${mode === "d" ? "primary" : ""}`} onClick={() => setMode("d")}>לפי מרחק</button>
            </div>
          )}

          {mode === "t" ? (
            <div className="builder-chips" aria-label="משך">
              {options.durations.map((m) => (
                <button type="button" key={m} className={`card-action ${m === minutes ? "primary" : ""}`}
                  onClick={() => setMinutes(m)}>{m} דק׳</button>
              ))}
              <label className="proposal-day">
                אחר
                <input type="number" inputMode="numeric" min={options.minutes.min} max={options.minutes.max}
                  value={minutes} onChange={(e) => setMinutes(Number(e.target.value))} aria-label="דקות" />
                דק׳
              </label>
            </div>
          ) : (
            <label className="proposal-day">
              מרחק
              <input inputMode="decimal" value={distance} onChange={(e) => setDistance(e.target.value)}
                placeholder={isSwim ? "1500" : "5.5"} aria-label={isSwim ? "מטרים" : "קילומטרים"} />
              {isSwim ? "מ׳" : "ק״מ"}
            </label>
          )}

          <label className="proposal-day">
            מיקוד
            <select value={focus} onChange={(e) => setFocus(e.target.value)}>
              {current.focus.map((f) => <option key={f.key} value={f.key}>{f.label}</option>)}
            </select>
          </label>

          <label className="proposal-day">
            יום
            <select value={day} onChange={(e) => setDay(e.target.value)}>
              <option value="">אבחר אחר כך</option>
              {options.days.map((d) => <option key={d.date} value={d.date}>{d.label}</option>)}
            </select>
          </label>

          {!amountOk && (
            <p className="proposal-note">
              {mode === "t"
                ? `משך בין ${options.minutes.min} ל־${options.minutes.max} דקות.`
                : range && (isSwim
                  ? `מרחק בין ${range.min} ל־${range.max} מטר.`
                  : `מרחק בין ${range.min / 1000} ל־${range.max / 1000} ק״מ.`)}
            </p>
          )}

          <div className="proposal-actions">
            <button type="submit" className="card-action primary" disabled={!amountOk || disabled}>בניית האימון</button>
            <button type="button" className="card-action" onClick={() => setOpen(false)}>ביטול</button>
          </div>
        </form>
      )}
    </article>
  );
}
