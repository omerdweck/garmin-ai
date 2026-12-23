import { useEffect, useState } from "react";

const seen = new Set<string>();

/** A tab's cards rise in on the first visit of a session; coming back shows them at once. */
export function useBoard(key: string): string {
  const [first] = useState(() => !seen.has(key));
  useEffect(() => {
    seen.add(key);
  }, [key]);
  return first ? "board enter" : "board";
}
