/**
 * What to tell the member when a request failed. Our own Hebrew words (from
 * the API, or from a job's answer) are shown as they are. Everything else is
 * the browser's or the code's ("Failed to fetch", "/api/feedback: 500") and
 * is replaced with `otherwise`.
 */
export function failureText(err: unknown, otherwise: string): string {
  const said = err instanceof Error ? err.message : "";
  if (/[\u0590-\u05FF]/.test(said)) return said;
  if (/: 429$/.test(said)) return "יותר מדי בקשות ברצף. אפשר לנסות שוב בעוד דקה.";
  return otherwise;
}

/** A whole number as typed ("1,500", " 320 "), or null for anything else. */
export function wholeNumber(typed: string): number | null {
  const text = typed.trim().replace(/^(\d{1,3})((?:,\d{3})+)$/, (_, a: string, b: string) => a + b.replaceAll(",", ""));
  return /^\d{1,9}$/.test(text) ? Number(text) : null;
}
