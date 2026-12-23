/**
 * One look per sport, used by every chart and screen: a shade from the orange
 * family, a line icon and a label. The shades alone are close to each other on
 * purpose (one design line), so a sport is always shown with its icon or label,
 * and the charts add a pattern to two of them (charts/theme.ts).
 */

import type { IconName } from "./components/icons";

export type Sport = "running" | "cycling" | "swimming" | "strength" | "walking" | "other";

export const SPORTS: { key: Sport; label: string; icon: IconName; color: string }[] = [
  { key: "running", label: "ריצה", icon: "run", color: "var(--sport-running)" },
  { key: "cycling", label: "רכיבה", icon: "bike", color: "var(--sport-cycling)" },
  { key: "swimming", label: "שחייה", icon: "swim", color: "var(--sport-swimming)" },
  { key: "strength", label: "כוח", icon: "weight", color: "var(--sport-strength)" },
  { key: "walking", label: "הליכה", icon: "steps", color: "var(--sport-walking)" },
  { key: "other", label: "אחר", icon: "spark", color: "var(--sport-other)" },
];

/** The schedule and the chat builder send the bot's emoji; the app draws its own icon instead. */
const BY_EMOJI: [string, Sport][] = [["🏃", "running"], ["🚴", "cycling"], ["🏊", "swimming"], ["🏋", "strength"], ["💪", "strength"], ["🚶", "walking"]];
export const iconOfEmoji = (emoji: string): IconName => sportOf(BY_EMOJI.find(([e]) => emoji.startsWith(e))?.[1] ?? "other").icon;

export const sportOf = (key: string | null) => SPORTS.find((s) => s.key === key) ?? SPORTS[SPORTS.length - 1];
