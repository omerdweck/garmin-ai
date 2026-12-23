import { useSyncExternalStore } from "react";

const query = window.matchMedia("(min-width: 1000px)");

/** True where the sidebar and the 12-column board are (desktop.css). */
export function useWide(): boolean {
  return useSyncExternalStore(
    (fn) => {
      query.addEventListener("change", fn);
      return () => query.removeEventListener("change", fn);
    },
    () => query.matches,
  );
}
