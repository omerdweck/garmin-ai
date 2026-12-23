import { useCallback, useEffect, useRef, useState } from "react";
import { apiGet, apiPost } from "../api";
import { hapticNotify, hapticSelect } from "../telegram";
import { onRefresh, refreshAll } from "./useApi";

type Status = { last_synced_at: string | null; syncing: boolean; linked: boolean };
type SyncResult = "started" | "syncing" | "fresh" | "busy" | "unlinked" | "preview";

const POLL_MS = 10_000;
// The scheduled sync runs twice a day; past this, something is wrong (the watch, the login).
const STALE_HOURS = 26;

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
  fresh: "הנתונים כבר עדכניים",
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

  const load = useCallback(async () => {
    try {
      const next = await apiGet<Status>("/api/sync-status");
      setStatus(next);
      setNow(Date.now());
      const finished = wasSyncing.current && !next.syncing;
      wasSyncing.current = next.syncing;
      if (finished) {
        if (asked.current) hapticNotify("success");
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
    try {
      const { status: result } = await apiPost<{ status: SyncResult }>("/api/sync");
      if (result === "started" || result === "syncing") {
        setStatus((s) => (s ? { ...s, syncing: true } : s));
        wasSyncing.current = true;
        asked.current = true;
      }
      if (result === "busy") hapticNotify("warning");
      setNote(NOTES[result] ?? null);
    } catch {
      hapticNotify("error");
      setNote("לא הצלחתי להתחיל סנכרון");
    }
  };

  const last = status?.last_synced_at ?? null;
  return {
    sync,
    syncing: !!status?.syncing,
    linked: !!status?.linked,
    stale: last !== null && now - new Date(last).getTime() > STALE_HOURS * 3_600_000,
    text: note ?? (status?.syncing ? "מסנכרן עם Garmin…" : last ? ago(last, now) : status ? "עוד לא סונכרן" : ""),
  };
}
