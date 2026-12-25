import { useEffect, useState, type CSSProperties, type ReactNode } from "react";
import { apiGet } from "../api";
import { onRefresh } from "../hooks/useApi";
import { distance, watchTime, when } from "../format";
import { useOpenActivity } from "../nav";
import { sportOf } from "../sports";
import "../screens/activity.css";
import { Icon } from "./icons";
import { WorkoutMuscles } from "./MuscleSheet";
import { Card, EmptyState, RETRY } from "./ui";
import { WorkoutCalendar } from "./WorkoutCalendar";

export type ActivityRow = {
  id: number; name: string; sport: string; type: string; start: string;
  seconds: number; meters: number; avg_hr: number | null; manual: boolean;
};

const LATEST = 10;

/**
 * The latest workouts, newest first; the rest are in the month calendar. Tapping one opens its page; a strength
 * workout opens its muscle map first. `id` is a nav target.
 */
export function ActivityList({ id, footer }: { id?: string; footer?: ReactNode }) {
  const [muscles, setMuscles] = useState<ActivityRow | null>(null);
  const open = useOpenActivity();
  const [rows, setRows] = useState<ActivityRow[] | null>(null);
  const [calendar, setCalendar] = useState(false);
  const [failed, setFailed] = useState(false);

  const load = async () => {
    try {
      const body = await apiGet<{ activities: ActivityRow[] }>(`/api/activities?limit=${LATEST}`);
      setRows(body.activities);
      setFailed(false);
    } catch {
      setFailed(true);
      setRows((prev) => prev ?? []);
    }
  };

  const press = (a: ActivityRow) => (a.sport === "strength" && !a.manual ? setMuscles(a) : open(a.id));

  useEffect(() => {
    void load();
    return onRefresh(() => load());
  }, []);

  return (
    <Card id={id} className="d6 m12" title="אימונים אחרונים" icon="bars" caption="אימון כוח נפתח במפת שרירים. שאר האימונים נפתחים במפה ובגרפים.">
      {rows === null ? (
        <div className="skeleton" style={{ height: 180 }} />
      ) : failed && rows.length === 0 ? (
        <EmptyState icon="alert" text="רשימת האימונים לא נטענה." action={RETRY} />
      ) : rows.length === 0 ? (
        <EmptyState icon="watch" text="עוד אין אימונים. אחרי שהשעון יסתנכרן עם Garmin, הם יופיעו כאן." />
      ) : (
        <div className="activity-scroll">
        <ul className="list activity-list">
          {rows.map((a) => {
            const sport = sportOf(a.sport);
            return (
              <li key={a.id}>
                <button onClick={() => press(a)}>
                  <span className="icon-circle" style={{ "--tone": sport.color } as CSSProperties}><Icon name={sport.icon} size={20} /></span>
                  <span className="activity-text">
                    <span className="activity-name">{a.name || sport.label}{a.manual && <small className="sub"> (הוזן ידנית)</small>}</span>
                    <span className="stat-sub">{when(a.start)}</span>
                  </span>
                  <span className="activity-numbers">
                    {a.meters > 0 && <bdi className="num" dir="rtl">{distance(a.meters, a.sport)}</bdi>}
                    <span className="stat-sub num">{watchTime(a.seconds)}</span>
                  </span>
                  <span className="chevron" aria-hidden="true"><Icon name="chevronLeft" size={18} /></span>
                </button>
              </li>
            );
          })}
        </ul>
        <button type="button" className="more" onClick={() => setCalendar(true)}>עוד אימונים</button>
        </div>
      )}
      {footer}
      {calendar && <WorkoutCalendar onOpen={press} onClose={() => setCalendar(false)} />}
      {muscles && <WorkoutMuscles activity={muscles} onClose={() => setMuscles(null)} />}
    </Card>
  );
}
