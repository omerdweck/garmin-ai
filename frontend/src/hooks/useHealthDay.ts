import { useEffect, useState } from "react";
import { apiGet, LoggedOutError, waitForJob } from "../api";
import { failureText } from "../errors";
import type { Segment } from "../components/marks";
import { onRefresh } from "./useApi";

export type TimePoint = [number, number];
export type Totals = {
  steps: number | null; step_goal: number | null; distance_m: number | null;
  calories: number | null; active_calories: number | null; floors: number | null; intensity_minutes: number | null;
  avg_hr: number | null; resting_hr: number | null; min_hr: number | null; max_hr: number | null;
  avg_stress: number | null;
  battery_now: number | null; battery_high: number | null; battery_low: number | null;
  battery_charged: number; battery_drained: number;
};
export type Night = {
  minutes: number; deep: number; light: number; rem: number; awake: number;
  score: number | null; qualifier: string | null; bed: string | null; wake: string | null;
  hrv: number | null; respiration: number | null;
  /** Stage by stage; empty when Garmin only sent the totals. */
  timeline: Segment[];
};
export type Day = {
  start: number; end: number; now: number; empty: boolean; last_reading_at: number | null;
  summary: Totals; sleep: Night | null;
  hr: TimePoint[]; stress: TimePoint[]; battery: TimePoint[]; steps: TimePoint[];
};

type Answer = { day: Day } | { job: string };

/** The newest day with readings that the server already has, and how many days ago it was. */
export function getLatestDay(): Promise<(Day & { offset: number }) | null> {
  return apiGet<{ day: (Day & { offset: number }) | null }>("/api/health-day/latest").then((r) => r.day).catch(() => null);
}

/** Today's readings, or until they arrive (and when there are none yet) the newest day's. */
export function useLatestDay(): { day: (Day & { offset: number }) | null; loading: boolean } {
  const today = useHealthDay(0);
  const [latest, setLatest] = useState<(Day & { offset: number }) | null>(null);
  const [asked, setAsked] = useState(false);
  useEffect(() => {
    let live = true;
    void getLatestDay().then((d) => {
      if (!live) return;
      setLatest(d);
      setAsked(true);
    });
    return () => { live = false; };
  }, []);
  if (today.day && !today.day.empty) return { day: { ...today.day, offset: 0 }, loading: false };
  return { day: latest, loading: !latest && (today.loading || !asked) };
}

/**
 * One calendar day (offset 0 = today so far). The server answers at once
 * when it has the day cached; otherwise the worker fetches it from Garmin
 * and we wait on the job, the way the chat does.
 */
export function useHealthDay(offset: number) {
  const [state, setState] = useState<{ day?: Day; error?: string; loading: boolean }>({ loading: true });
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    let live = true;
    // The day on screen stays (dimmed) until the next one is here, so its charts move to it.
    setState((s) => ({ day: s.day, loading: true }));
    (async () => {
      try {
        const answer = await apiGet<Answer>(`/api/health-day?offset=${offset}`);
        if ("day" in answer) return live && setState({ day: answer.day, loading: false });
        const result = (await waitForJob(answer.job, 90_000)) as { ok: boolean; message?: string; day?: Day };
        if (!live) return;
        setState(result.ok && result.day ? { day: result.day, loading: false } : { error: result.message ?? "הנתונים לא נטענו.", loading: false });
      } catch (err) {
        if (err instanceof LoggedOutError) throw err;
        if (live) setState({ error: failureText(err, "הנתונים לא נטענו."), loading: false });
      }
    })();
    return () => { live = false; };
  }, [offset, attempt]);
  // The sync button and pull-to-refresh reload every card through
  // refreshAll(); without this the day kept the numbers it opened with.
  // The server drops its cached copy of today when a sync starts.
  useEffect(() => onRefresh(async () => setAttempt((a) => a + 1)), []);
  return { ...state, retry: () => setAttempt((a) => a + 1) };
}

