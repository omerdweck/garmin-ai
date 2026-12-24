import { useState, type CSSProperties } from "react";
import type { DoneItem, PlannedItem, Schedule, ScheduleDay } from "../api";
import { fmt } from "../format";
import { useApi } from "../hooks/useApi";
import { useNav } from "../nav";
import { sportOf } from "../sports";
import { hapticSelect } from "../telegram";
import type { ActivityRow } from "./ActivityList";
import { Icon } from "./icons";
import { WorkoutMuscles } from "./MuscleSheet";
import { Card, EmptyState, RETRY } from "./ui";
import { WorkoutSheet } from "./WorkoutSheet";
import "./planner.css";

type Item = { done: DoneItem } | { planned: PlannedItem };

const LETTERS = ["א׳", "ב׳", "ג׳", "ד׳", "ה׳", "ו׳", "ש׳"];

const finished = (day: ScheduleDay): DoneItem[] => [...day.planned.flatMap((p) => (p.activity ? [p.activity] : [])), ...day.done];
/** What a tap on the day can open: what was done, then what is still planned. */
const openable = (day: ScheduleDay): Item[] => [
  ...finished(day).map((done) => ({ done })),
  ...day.planned.filter((p) => p.state === "planned").map((planned) => ({ planned })),
];

const asRow = (a: DoneItem): ActivityRow => ({
  id: a.id, name: a.name, sport: a.sport, type: a.sport, start: a.start, seconds: a.seconds, meters: (a.km ?? 0) * 1000, avg_hr: null, manual: a.manual,
});

/**
 * The training week across the top of the workouts tab on a phone. A tap on
 * a day opens its workout; a day with more than one asks which.
 */
export function WeekCard() {
  const nav = useNav();
  const [offset, setOffset] = useState(0);
  const { data, error } = useApi<Schedule>(`/api/schedule?offset=${offset}`);
  const [picked, setPicked] = useState<string | null>(null);
  const [plannedId, setPlannedId] = useState<number | null>(null);
  const [muscles, setMuscles] = useState<ActivityRow | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const go = (by: number) => { hapticSelect(); setPicked(null); setNotice(null); setOffset(offset + by); };
  const open = (item: Item) => {
    if ("planned" in item) setPlannedId(item.planned.id);
    // As in the list of workouts: strength opens its muscle map first.
    else if (item.done.sport === "strength" && !item.done.manual) setMuscles(asRow(item.done));
    else nav.openActivity(item.done.id);
  };
  const press = (day: ScheduleDay) => {
    hapticSelect();
    setNotice(null);
    const items = openable(day);
    if (items.length === 1) { setPicked(null); open(items[0]); } else setPicked(picked === day.date ? null : day.date);
  };

  const range = data ? `${data.days[0].short}–${data.days[6].short}` : "";
  const title = offset === 0 ? "השבוע" : offset === -1 ? "שבוע שעבר" : offset === 1 ? "שבוע הבא" : "";
  const all = data?.days.flatMap(finished) ?? [];
  const km = all.reduce((sum, a) => sum + (a.km ?? 0), 0);
  const day = data?.days.find((d) => d.date === picked);

  return (
    <Card id="workouts-schedule" title="השבוע באימונים" icon="calendar" className="m12 week-card">
      <div className="pl-nav">
        <button type="button" className="pl-btn small" disabled={!data?.can_prev} onClick={() => go(-1)} aria-label="שבוע קודם"><Icon name="chevronRight" size={18} /></button>
        <span>{title && `${title} · `}<bdi className="num">{range}</bdi></span>
        <button type="button" className="pl-btn small" disabled={!data?.can_next} onClick={() => go(1)} aria-label="שבוע הבא"><Icon name="chevronLeft" size={18} /></button>
      </div>
      {error && !data ? <EmptyState icon="alert" text="הלו״ז לא נטען." action={RETRY} /> : !data ? <div className="skeleton" style={{ height: 128 }} /> : (
        <>
          <ul className="week" aria-label="ימי השבוע">
            {data.days.map((d, i) => <li key={d.date}><DayCell day={d} letter={LETTERS[i]} open={picked === d.date} onPress={() => press(d)} /></li>)}
          </ul>
          {day && <Pick day={day} onOpen={open} />}
          <p className="week-total">
            {all.length === 0 ? "עוד לא בוצעו אימונים בשבוע הזה." : (
              <>
                <span><b className="num">{all.length}</b> {all.length === 1 ? "אימון" : "אימונים"}</span>
                <span><b className="num">{fmt(all.reduce((sum, a) => sum + a.seconds, 0) / 3600, 1)}</b> שעות</span>
                {km > 0 && <span><b className="num">{fmt(km, 1)}</b> ק״מ</span>}
              </>
            )}
          </p>
        </>
      )}
      {notice && <p className="pl-notice" role="status">{notice}</p>}
      {plannedId !== null && <WorkoutSheet id={plannedId} onClose={() => setPlannedId(null)} onDone={setNotice} />}
      {muscles && <WorkoutMuscles activity={muscles} onClose={() => setMuscles(null)} />}
    </Card>
  );
}

function DayCell({ day, letter, open, onPress }: { day: ScheduleDay; letter: string; open: boolean; onPress(): void }) {
  const done = finished(day);
  const items = openable(day);
  const missed = !items.length && day.planned.some((p) => p.state === "missed");
  const first = done[0]?.sport ?? day.planned.find((p) => p.state === "planned")?.sport;
  const sport = first ? sportOf(first) : null;
  const what = done.length ? `בוצע: ${sport!.label}` : items.length ? `מתוכנן: ${sport!.label}` : missed ? "אימון שלא בוצע" : "ללא אימון";
  return (
    <button
      type="button" aria-expanded={items.length === 1 ? undefined : open} aria-label={`יום ${day.name} ${day.short}, ${what}${items.length > 1 ? `, ${items.length} אימונים` : ""}`}
      className={["cell", done.length && "done", !done.length && items.length && "planned", day.is_today && "now"].filter(Boolean).join(" ")}
      style={sport ? ({ "--tone": sport.color } as CSSProperties) : undefined}
      onClick={onPress}
    >
      <span>{letter}</span>
      <b className="num">{Number(day.date.slice(8))}</b>
      <Icon name={sport?.icon ?? "rest"} size={20} />
      {items.length > 1 && <small className="num">{items.length}</small>}
    </button>
  );
}

/** Under the week: the workouts of a day that has several, or why there is nothing to open. */
function Pick({ day, onOpen }: { day: ScheduleDay; onOpen(item: Item): void }) {
  const items = openable(day);
  const missed = day.planned.filter((p) => p.state === "missed");
  return (
    <div className="week-pick" role="status">
      <b>יום {day.name}</b>
      {items.map((item) => {
        const w = "done" in item ? item.done : item.planned;
        const sport = sportOf(w.sport);
        return (
          <button key={`${"done" in item ? "a" : "p"}${w.id}`} type="button" className="btn" onClick={() => onOpen(item)}>
            <Icon name={sport.icon} size={18} />
            <span>{w.name || sport.label}</span>
            <span className="sub">{"done" in item ? <><span className="num">{item.done.minutes ?? 0}</span> דק׳</> : "מתוכנן"}</span>
            <Icon name="chevronLeft" size={16} />
          </button>
        );
      })}
      {missed.map((p) => <span key={p.id} className="sub">{p.name}, לא בוצע</span>)}
      {!items.length && day.template.map((t, i) => <span key={i} className="sub">{t.title}</span>)}
      {!items.length && !missed.length && !day.template.length && <span className="sub">אין אימון ביום הזה.</span>}
    </div>
  );
}
