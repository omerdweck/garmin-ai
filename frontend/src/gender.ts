/**
 * How to address the member: masculine, feminine, or neither.
 *
 * The value comes from the server (Garmin's profile, or the member's own
 * correction on the settings page) and is set once, before any screen that
 * uses it renders. A plain module value rather than a React context, so the
 * messages in api.ts can use it too; App subscribes and re-renders on change.
 *
 * g() takes all three forms, so a sentence can't be added with one missing.
 */

import { useSyncExternalStore } from "react";

export type Gender = "male" | "female" | null;

let current: Gender = null;
const listeners = new Set<() => void>();

export function setGender(value: Gender | undefined) {
  current = value ?? null;
  listeners.forEach((fn) => fn());
}

export function useGender(): Gender {
  return useSyncExternalStore(
    (fn) => {
      listeners.add(fn);
      return () => listeners.delete(fn);
    },
    () => current,
  );
}

/** The right form of a phrase: g("קח", "קחי", "כדאי לקחת"). */
export function g(male: string, female: string, neutral: string): string {
  return current === "male" ? male : current === "female" ? female : neutral;
}
