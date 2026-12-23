import { watchTime, when } from "../format";
import { useApi } from "../hooks/useApi";
import { useNav } from "../nav";
import type { ActivityRow } from "./ActivityList";
import { MuscleMap, type MuscleSummary } from "./MuscleMap";
import { Sheet } from "./Sheet";
import { EmptyState, RETRY } from "./ui";

const NO_SETS = "Garmin לא זיהתה כאן סטים. היא רושמת אותם כשמפעילים בשעון אימון כוח.";

/** One strength workout: the muscles it trained, and the way to its full page. */
export function WorkoutMuscles({ activity, onClose }: { activity: ActivityRow; onClose(): void }) {
  const nav = useNav();
  const { data, error } = useApi<{ muscles: MuscleSummary | null }>(`/api/activities/${activity.id}`);
  return (
    <Sheet title={activity.name || "אימון כוח"} sub={<>{when(activity.start)}, <span className="num">{watchTime(activity.seconds)}</span></>} onClose={onClose}>
      <Body data={data ? data.muscles : undefined} error={error} />
      <button type="button" className="btn primary" style={{ marginTop: 16 }} onClick={() => { onClose(); nav.openActivity(activity.id); }}>לכל פרטי האימון</button>
    </Sheet>
  );
}

/** What was trained over the last month, all strength workouts together. */
export function MonthMuscles({ onClose }: { onClose(): void }) {
  const { data, error } = useApi<MuscleSummary & { workouts: number; workouts_with_sets: number }>("/api/muscles?days=30");
  return (
    <Sheet
      title="השרירים שעבדו החודש" onClose={onClose}
      sub={data ? <><span className="num">{data.workouts}</span> אימוני כוח ב־30 הימים האחרונים, <span className="num">{data.sets}</span> סטים</> : "30 הימים האחרונים"}
    >
      <Body data={data ?? undefined} error={error} />
    </Sheet>
  );
}

function Body({ data, error }: { data: MuscleSummary | null | undefined; error: boolean }) {
  if (error) return <EmptyState icon="alert" text="מפת השרירים לא נטענה." action={RETRY} />;
  if (data === undefined) return <div className="skeleton" style={{ height: 320 }} />;
  if (!data || data.muscles.length === 0) return <EmptyState icon="weight" text={NO_SETS} />;
  return <MuscleMap data={data} />;
}

