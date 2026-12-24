import { useEffect, useRef, useState } from "react";
import { RANGE_LABELS, useRange, type RangeKind } from "../range";
import { hapticSelect } from "../telegram";
import { GlassSegmented } from "./GlassSegmented";
import { Icon } from "./icons";

/**
 * True once the period bar has stuck to the top of the screen: a
 * zero-height marker sits just above it, and the bar is stuck exactly
 * when that marker has scrolled out past the top.
 */
function useStuck() {
  const marker = useRef<HTMLDivElement>(null);
  const [stuck, setStuck] = useState(false);
  useEffect(() => {
    const el = marker.current;
    if (!el || !("IntersectionObserver" in window)) return;
    const observer = new IntersectionObserver(
      ([entry]) => setStuck(!entry.isIntersecting && entry.boundingClientRect.top < 40),
      { rootMargin: "-12px 0px 0px 0px" },
    );
    observer.observe(el);
    return () => observer.disconnect();
  }, []);
  return { marker, stuck };
}

/**
 * A pill switch for week / month / year, and under it the period with
 * round arrows. In a right-to-left page the "older" arrow sits on the
 * right, where reading starts - the same way the bot's weekly schedule pages.
 * The period bar stays at the top while the tab scrolls (polish.css), so
 * the last chart on the page is still one tap from the previous week.
 */
/**
 * A "day" option one tab adds in front of week / month / year. The day
 * stays the tab's own state, not the shared range: the other tabs have no
 * day view, so switching to them must not land on one.
 */
export type DayOption = {
  active: boolean;
  label: string;
  canGoBack: boolean;
  canGoForward: boolean;
  select(on: boolean): void;
  back(): void;
  forward(): void;
};

export function RangeSelector({ day }: { day?: DayOption } = {}) {
  const shared = useRange();
  const kinds: (RangeKind | "day")[] = day ? ["day", "week", "month", "year"] : ["week", "month", "year"];
  const range = day?.active ? day : shared;
  const { marker, stuck } = useStuck();
  const step = (go: () => void) => () => {
    hapticSelect();
    go();
  };

  return (
    <div className="range-row">
      <GlassSegmented
        className="range-seg"
        label="טווח"
        options={kinds.map((kind) => ({ key: kind, label: kind === "day" ? "יום" : RANGE_LABELS[kind] }))}
        value={day?.active ? "day" : shared.kind}
        onChange={(kind) => {
          if (kind === "day") return day?.select(true);
          day?.select(false);
          shared.setKind(kind);
        }}
      />
      <div ref={marker} className="range-sentinel" aria-hidden="true" />
      <div className={`range-nav${stuck ? " stuck" : ""}`}>
        <button className="arrow" onClick={step(range.back)} disabled={!range.canGoBack} aria-label="התקופה הקודמת">
          <Icon name="chevronRight" size={20} />
        </button>
        <div className="range-label">{range.label.split(" · ").map((part, i) => <span key={part}>{i > 0 && <i> · </i>}{part}</span>)}</div>
        <button className="arrow" onClick={step(range.forward)} disabled={!range.canGoForward} aria-label="התקופה הבאה">
          <Icon name="chevronLeft" size={20} />
        </button>
      </div>
    </div>
  );
}
