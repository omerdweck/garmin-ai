import { useCallback, useState } from "react";
import { hapticSelect } from "../telegram";

/** Which series of a chart the reader has switched off. */
export function useHidden(): [string[], (key: string) => void] {
  const [hidden, setHidden] = useState<string[]>([]);
  return [hidden, useCallback((key) => setHidden((h) => (h.includes(key) ? h.filter((k) => k !== key) : [...h, key])), [])];
}

/** A chart's legend, where tapping a series hides or shows it. */
export function Switches({ items, hidden, onToggle }: {
  items: readonly { key: string; label: string; color: string }[]; hidden: string[]; onToggle(key: string): void;
}) {
  return (
    <div className="switches" role="group" aria-label="מה מוצג בגרף">
      {items.map((s) => {
        const on = !hidden.includes(s.key);
        // The last one stays: an empty chart answers nothing.
        const last = on && hidden.length >= items.length - 1;
        return (
          <button key={s.key} type="button" aria-pressed={on} disabled={last} onClick={() => { hapticSelect(); onToggle(s.key); }}>
            <i style={{ background: s.color }} />{s.label}
          </button>
        );
      })}
    </div>
  );
}
