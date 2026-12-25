import { useState, type CSSProperties } from "react";
import { distance, watchTime } from "../format";
import { useApi } from "../hooks/useApi";
import { sportOf } from "../sports";
import { hapticSelect } from "../telegram";
import type { ActivityRow } from "./ActivityList";
import { Icon } from "./icons";
import { Sheet } from "./Sheet";
import { EmptyState } from "./ui";
import "./calendar.css";

type Month = { activities: ActivityRow[]; since: string | null };

const LETTERS = ["א׳", "ב׳", "ג׳", "ד׳", "ה׳", "ו׳", "ש׳"];
const keyOf = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
const dateOf = (key: string, day = 1) => new Date(Number(key.slice(0, 4)), Number(key.slice(5)) - 1, day);

// Kept while the app is open: back from a workout, the calendar opens on the same month.
let lastMonth: string | null = null;

/** Every workout by day, a month at a time. A day with one workout opens it; a day with more asks which. */
export function WorkoutCalendar({ onOpen, onClose }: { onOpen(a: ActivityRow): void; onClose(): void }) {
  const now = new Date();
  const current = keyOf(now);
  const [month, setMonth] = useState(lastMonth ?? current);
  const [picked, setPicked] = useState<number | null>(null);
  const { data, error } = useApi<Month>(`/api/activities/month?month=${month}`);

  const first = dateOf(month);
  const count = new Date(first.getFullYear(), first.getMonth() + 1, 0).getDate();
  const byDay = new Map<number, ActivityRow[]>();
  for (const a of data?.activities ?? []) {
    const day = Number(a.start.slice(8, 10));
    byDay.set(day, [...(byDay.get(day) ?? []), a]);
  }
  const go = (by: number) => {
    hapticSelect();
    const next = keyOf(new Date(first.getFullYear(), first.getMonth() + by, 1));
    lastMonth = next;
    setPicked(null);
    setMonth(next);
  };
  const press = (day: number, items: ActivityRow[]) => {
    hapticSelect();
    if (items.length === 1) onOpen(items[0]);
    else setPicked(picked === day ? null : day);
  };
  const seconds = (data?.activities ?? []).reduce((sum, a) => sum + a.seconds, 0);

  return (
    <Sheet title="לוח האימונים" narrow className="cal-sheet" onClose={onClose}>
      <div className="cal-nav">
        {/* Without an answer yet the way back stays open: only a known start of the history closes it. */}
        <button type="button" className="icon-button" disabled={!!data && (!data.since || month <= data.since)} onClick={() => go(-1)} aria-label="החודש הקודם"><Icon name="chevronRight" size={20} /></button>
        <b aria-live="polite">{first.toLocaleDateString("he-IL", { month: "long", year: "numeric" })}</b>
        <button type="button" className="icon-button" disabled={month >= current} onClick={() => go(1)} aria-label="החודש הבא"><Icon name="chevronLeft" size={20} /></button>
      </div>
      {error ? <EmptyState icon="alert" text="האימונים של החודש לא נטענו. אפשר לעבור חודש ולחזור." /> : (
        <>
          <div className="cal" aria-busy={!data}>
            {LETTERS.map((d) => <span key={d} className="cal-head" aria-hidden="true">{d}</span>)}
            {Array.from({ length: count }, (_, i) => {
              const day = i + 1;
              const items = byDay.get(day) ?? [];
              const sport = items[0] && sportOf(items[0].sport);
              return (
                <button
                  key={day} type="button" disabled={!items.length}
                  className={["cal-day", items.length && "has", month === current && day === now.getDate() && "now"].filter(Boolean).join(" ")}
                  aria-expanded={items.length > 1 ? picked === day : undefined}
                  aria-label={`${day} בחודש, ${!items.length ? "ללא אימון" : items.length === 1 ? sport!.label : `${items.length} אימונים`}`}
                  style={{ gridColumnStart: day === 1 ? first.getDay() + 1 : undefined, ...(sport && { "--tone": sport.color }) } as CSSProperties}
                  onClick={() => press(day, items)}
                >
                  <b className="num">{day}</b>
                  {sport && <Icon name={sport.icon} size={18} />}
                  {items.length > 1 && <small className="num">{items.length}</small>}
                </button>
              );
            })}
          </div>
          {picked !== null && (
            <div className="cal-pick" role="status">
              {(byDay.get(picked) ?? []).map((a) => {
                const sport = sportOf(a.sport);
                return (
                  <button key={a.id} type="button" className="btn" onClick={() => onOpen(a)}>
                    <Icon name={sport.icon} size={18} />
                    <span>{a.name || sport.label}</span>
                    <bdi className="sub num" dir="rtl">{a.meters > 0 ? distance(a.meters, a.sport) : watchTime(a.seconds)}</bdi>
                    <Icon name="chevronLeft" size={16} />
                  </button>
                );
              })}
            </div>
          )}
          <p className="cal-total sub">
            {!data ? "טוען…" : !data.activities.length ? "אין אימונים בחודש הזה." : (
              <><b className="num">{data.activities.length}</b> {data.activities.length === 1 ? "אימון" : "אימונים"} בחודש, <b className="num">{(seconds / 3600).toFixed(1)}</b> שעות</>
            )}
          </p>
        </>
      )}
    </Sheet>
  );
}
