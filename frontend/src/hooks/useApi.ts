import { useEffect, useRef, useState } from "react";
import { apiGet, LoggedOutError } from "../api";

/**
 * Two parts of a screen asking for the same path at the same moment (the
 * top bar and the home tab both read /api/today) share one request. Kept
 * for a few seconds only: switching tabs still brings fresh numbers.
 */
const SHARE_MS = 5_000;
const recent = new Map<string, { at: number; promise: Promise<unknown> }>();

function shared<T>(path: string): Promise<T> {
  const hit = recent.get(path);
  if (hit && Date.now() - hit.at < SHARE_MS) return hit.promise as Promise<T>;
  const promise = apiGet<T>(path);
  recent.set(path, { at: Date.now(), promise });
  promise.catch(() => recent.delete(path));
  return promise;
}

/**
 * Pull-to-refresh and "try again": everything on screen that fetched
 * something registers here, and refreshAll() asks all of it again at
 * once. A registry rather than a key passed down to every screen, so a
 * card added later is refreshed without anyone remembering to wire it.
 */
type Refetch = () => Promise<unknown>;
const refetchers = new Set<Refetch>();

/** Register a refetch for refreshAll(); returns the unregister function (an effect's cleanup). */
export function onRefresh(refetch: Refetch): () => void {
  refetchers.add(refetch);
  return () => {
    refetchers.delete(refetch);
  };
}

/** Refetches everything mounted; resolves once every request has settled. */
export function refreshAll(): Promise<void> {
  recent.clear(); // a refresh that got the cached answer back would refresh nothing
  return Promise.allSettled([...refetchers].map((refetch) => refetch())).then(() => undefined);
}

/**
 * GETs a path; refetches whenever it changes. data stays null while loading,
 * unless `keep` is set: then the previous answer stays, marked `stale`, so a
 * chart can move from the old range to the new one. The screen dims it.
 */
export function useApi<T>(path: string, keep = false): { data: T | null; error: boolean; stale: boolean } {
  const [state, setState] = useState<{ path: string; data: T | null; error: boolean }>({
    path,
    data: null,
    error: false,
  });
  const previous = useRef<T | null>(null);
  if (state.data) previous.current = state.data;
  const current = useRef(path);
  current.current = path;

  useEffect(() => {
    let alive = true;
    setState({ path, data: null, error: false });
    shared<T>(path)
      .then((data) => alive && setState({ path, data, error: false }))
      .catch((err) => {
        if (!alive) return;
        setState({ path, data: null, error: true });
        if (err instanceof LoggedOutError) throw err; // App.tsx shows the login screen
      });
    return () => {
      alive = false;
    };
  }, [path]);

  // A refresh keeps the numbers on screen until the new ones arrive (no
  // flash of skeletons under the finger), and a failed one keeps them too:
  // slightly old data beats an error where a moment ago there were numbers.
  useEffect(
    () =>
      onRefresh(() => {
        const asked = current.current;
        return shared<T>(asked)
          .then((data) => {
            if (current.current === asked) setState({ path: asked, data, error: false });
          })
          .catch(() => {
            if (current.current === asked) setState((s) => (s.data ? s : { path: asked, data: null, error: true }));
          });
      }),
    [],
  );

  if (state.path === path && (state.data || state.error || !keep)) return { data: state.data, error: state.error, stale: false };
  // Never pass the previous period's data off as the new period's.
  return { data: keep ? previous.current : null, error: false, stale: keep && previous.current !== null };
}
