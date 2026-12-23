import { useState } from "react";
import { sportOf } from "../sports";
import { hapticSelect } from "../telegram";
import { Icon } from "./icons";

export type WeekDay = {
  date: string;
  planned: { name: string; sport: string; on_watch: boolean }[];
  done: { name: string; sport: string; minutes: number }[];
};

const DAY_NAMES = ["א׳", "ב׳", "ג׳", "ד׳", "ה׳", "ו׳", "ש׳"];
const FULL_DAY_NAMES = ["ראשון", "שני", "שלישי", "רביעי", "חמישי", "שישי", "שבת"];

function todayIso(): string {
  const d = new Date();
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

/** The week in seven squares; tapping one names what was done or planned that day. */
export function WeekStrip({ week }: { week: WeekDay[] }) {
  const today = todayIso();
  const [picked, setPicked] = useState<number | null>(null);
  const day = picked === null ? null : week[picked];
  return (
    <div>
      <ul className="week" aria-label="השבוע">
        {week.map((d, i) => {
          const done = d.done.length > 0;
          const planned = !done && d.planned.length > 0;
          const cls = ["cell", done && "done", d.date === today && "now", planned && "planned"].filter(Boolean).join(" ");
          const what = done ? "בוצע" : planned ? "מתוכנן" : "ללא אימון";
          return (
            <li key={d.date}>
              <button
                type="button" className={cls} aria-pressed={picked === i} aria-label={`יום ${FULL_DAY_NAMES[i]}, ${what}`}
                onClick={() => { hapticSelect(); setPicked(picked === i ? null : i); }}
              >
                <span>{DAY_NAMES[i]}</span>
                <Icon name={done ? "check" : planned ? sportOf(d.planned[0].sport).icon : "rest"} size={20} stroke={done ? 2.4 : 1.7} />
              </button>
            </li>
          );
        })}
      </ul>
      {day && (
        <div className="week-pick" role="status">
          <b>יום {FULL_DAY_NAMES[picked!]}</b>
          {day.done.length + day.planned.length === 0 && <span className="sub">אין אימון</span>}
          {day.done.map((w, i) => (
            <span key={`d${i}`} className="icon-inline"><Icon name={sportOf(w.sport).icon} size={17} />{w.name}, <span className="num">{w.minutes}</span> דק׳, בוצע</span>
          ))}
          {day.planned.map((w, i) => (
            <span key={`p${i}`} className="icon-inline sub"><Icon name={sportOf(w.sport).icon} size={17} />{w.name}, מתוכנן{w.on_watch ? " ונמצא בשעון" : ""}</span>
          ))}
        </div>
      )}
    </div>
  );
}
