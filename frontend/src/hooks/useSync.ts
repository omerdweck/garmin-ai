import { useCallback, useEffect, useRef, useState } from "react";
import { apiGet, apiPost } from "../api";
import { hapticNotify, hapticSelect } from "../telegram";
import { onRefresh, refreshAll } from "./useApi";

type Status = { last_synced_at: string | null; watch_synced_at: string | null; syncing: boolean; linked: boolean };
type SyncResult = "started" | "syncing" | "busy" | "unlinked" | "preview";

const POLL_MS = 4_000;
// The scheduled sync runs twice a day; past this, something is wrong (the watch, the login).
const STALE_HOURS = 26;

/** "היום ב־11:54" / "אתמול ב־22:10" / "ב־23.12 בשעה 17:52" - when the watch reached Garmin Connect. */
function clockTime(iso: string, now: number): string {
  const at = new Date(iso);
  const time = at.toLocaleTimeString("he-IL", { hour: "2-digit", minute: "2-digit" });
  const midnight = (ms: number) => new Date(ms).setHours(0, 0, 0, 0);
  const days = Math.round((midnight(now) - midnight(at.getTime())) / 86_400_000);
  if (days === 0) return `היום ב־${time}`;
  if (days === 1) return `אתמול ב־${time}`;
  return `ב־${at.getDate()}.${at.getMonth() + 1} בשעה ${time}`;
}

/** What a sync the member asked for brought, in words. */
export type SyncOutcome = { title: string; watch: string | null; hint: string | null };

function outcome(before: Status | null, after: Status): SyncOutcome {
  const watch = after.watch_synced_at && `השעון הסתנכרן עם Garmin Connect ${clockTime(after.watch_synced_at, Date.now())}`;
  if (after.last_synced_at === (before?.last_synced_at ?? null)) {
    return { title: "הסנכרון לא הושלם", watch, hint: "אפשר לנסות שוב בעוד כמה דקות." };
  }
  const nothingNew = after.watch_synced_at !== null && after.watch_synced_at === before?.watch_synced_at;
  return {
    title: nothingNew ? "אין נתונים חדשים מהשעון" : "הסנכרון הושלם",
    watch,
    hint: nothingNew ? "אם חסר משהו, צריך לסנכרן את השעון ב־Garmin Connect ואז ללחוץ שוב על סנכרון." : null,
  };
}

/** "עודכן לפני 12 דק׳" - Hebrew's dual forms for one and two hours/days, numbers otherwise. */
function ago(iso: string, now: number): string {
  const minutes = Math.max(0, Math.floor((now - new Date(iso).getTime()) / 60_000));
  if (minutes < 1) return "עודכן הרגע";
  if (minutes < 60) return `עודכן לפני ${minutes} דק׳`;
  const hours = Math.floor(minutes / 60);
  if (hours === 1) return "עודכן לפני שעה";
  if (hours === 2) return "עודכן לפני שעתיים";
  if (hours < 24) return `עודכן לפני ${hours} שעות`;
  const days = Math.floor(hours / 24);
  if (days === 1) return "עודכן אתמול";
  if (days === 2) return "עודכן לפני יומיים";
  return `עודכן לפני ${days} ימים`;
}

const NOTES: Partial<Record<SyncResult, string>> = {
  busy: "Garmin עמוסים כרגע, אפשר לנסות שוב בעוד כמה דקות",
  preview: "זו תצוגה פרטית, בלי חיבור ל־Garmin",
};

/**
 * How fresh the numbers are, and the button that refreshes them (the profile
 * menu). Lives in the top bar, which every tab has: while a sync runs it
 * polls, and when it ends every card on screen reloads by itself.
 */
export function useSync() {
  const [status, setStatus] = useState<Status | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [now, setNow] = useState(() => Date.now());
  const wasSyncing = useRef(false);
  // Only a sync the user started here buzzes when it ends.
  const asked = useRef(false);
  // The status when it was asked for, to tell what the sync changed.
  const before = useRef<Status | null>(null);
  const [result, setResult] = useState<SyncOutcome | null>(null);
  const clearResult = useCallback(() => setResult(null), []);

  const load = useCallback(async () => {
    try {
      const next = await apiGet<Status>("/api/sync-status");
      setStatus(next);
      setNow(Date.now());
      const finished = wasSyncing.current && !next.syncing;
      wasSyncing.current = next.syncing;
      if (finished) {
        if (asked.current) {
          const failed = next.last_synced_at === (before.current?.last_synced_at ?? null);
          hapticNotify(failed ? "error" : "success");
          setResult(outcome(before.current, next));
        }
        asked.current = false;
        void refreshAll();
      }
    } catch {
      /* a status line is not worth an error */
    }
  }, []);

  useEffect(() => {
    void load();
    return onRefresh(load);
  }, [load]);

  useEffect(() => {
    const timer = window.setInterval(status?.syncing ? load : () => setNow(Date.now()), status?.syncing ? POLL_MS : 30_000);
    return () => window.clearInterval(timer);
  }, [status?.syncing, load]);

  useEffect(() => {
    if (!note) return;
    const timer = window.setTimeout(() => setNote(null), 5000);
    return () => window.clearTimeout(timer);
  }, [note]);

  const sync = async () => {
    hapticSelect();
    setNote(null);
    setResult(null);
    before.current = status;
    try {
      const { status: answer } = await apiPost<{ status: SyncResult }>("/api/sync");
      if (answer === "started" || answer === "syncing") {
        setStatus((s) => (s ? { ...s, syncing: true } : s));
        wasSyncing.current = true;
        asked.current = true;
      }
      if (answer === "busy") hapticNotify("warning");
      setNote(NOTES[answer] ?? null);
    } catch {
      hapticNotify("error");
      setNote("לא הצלחתי להתחיל סנכרון");
    }
  };

  const last = status?.last_synced_at ?? null;
  return {
    sync,
    result,
    clearResult,
    watch: status?.watch_synced_at ? `השעון הסתנכרן עם Garmin Connect ${clockTime(status.watch_synced_at, now)}` : null,
    syncing: !!status?.syncing,
    linked: !!status?.linked,
    stale: last !== null && now - new Date(last).getTime() > STALE_HOURS * 3_600_000,
    text: note ?? (status?.syncing ? "מסנכרן עם Garmin…" : last ? ago(last, now) : status ? "עוד לא סונכרן" : ""),
  };
}
