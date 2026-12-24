/**
 * The small drawings: gauges, rings, sparklines and last night's timeline.
 * Plain SVG and not ECharts, so the home tab draws without the charts library.
 */

import { useEffect, useId, useRef, useState, type KeyboardEvent, type PointerEvent, type ReactNode } from "react";

const clamp = (v: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, v));

/** False on the first frame, then true: what turns a finished arc into one that fills. */
function useDrawn(): boolean {
  const [drawn, setDrawn] = useState(false);
  useEffect(() => {
    const frame = requestAnimationFrame(() => requestAnimationFrame(() => setDrawn(true)));
    // A page opened in the background gets no frames: show the result anyway.
    const late = window.setTimeout(() => setDrawn(true), 300);
    return () => {
      cancelAnimationFrame(frame);
      window.clearTimeout(late);
    };
  }, []);
  return drawn;
}

/** A half-circle gauge with its percentage. Past the goal it stays full and the number goes on. */
export function Arc({ value, goal, label }: { value: number; goal: number; label: string }) {
  const id = useId();
  const drawn = useDrawn();
  const pct = goal > 0 ? Math.round((value / goal) * 100) : 0;
  const length = Math.PI * 48;
  const filled = drawn ? clamp(pct, 0, 100) / 100 : 0;
  return (
    <svg className="arc" viewBox="0 0 120 70" role="img" aria-label={`${label}: ${pct}% מהיעד`}>
      <defs>
        <linearGradient id={id} gradientUnits="userSpaceOnUse" x1="8" y1="0" x2="112" y2="0">
          <stop offset="0" stopColor="var(--orange)" /><stop offset="1" stopColor="var(--accent)" />
        </linearGradient>
      </defs>
      <path d="M12 60a48 48 0 0 1 96 0" fill="none" stroke="var(--track)" strokeWidth="11" strokeLinecap="round" />
      <path
        className="fill-in" d="M12 60a48 48 0 0 1 96 0" fill="none" stroke={`url(#${id})`} strokeWidth="11" strokeLinecap="round"
        strokeDasharray={length} style={{ strokeDashoffset: length * (1 - filled), opacity: filled > 0 ? 1 : 0 }}
      />
      <text x="60" y="58" textAnchor="middle" direction="ltr">{pct}%</text>
    </svg>
  );
}

/** A 0-100 score as a ring; the number is written beside it. */
export function RingMark({ value }: { value: number }) {
  const drawn = useDrawn();
  const length = 2 * Math.PI * 31;
  return (
    <svg className="ring-mark" viewBox="0 0 74 74" aria-hidden="true">
      <circle cx="37" cy="37" r="31" fill="none" stroke="var(--track)" strokeWidth="8" />
      <circle
        className="fill-in" cx="37" cy="37" r="31" fill="none" stroke="var(--orange)" strokeWidth="8" strokeLinecap="round"
        transform="rotate(-90 37 37)" strokeDasharray={length}
        style={{ strokeDashoffset: length * (1 - (drawn ? clamp(value, 0, 100) / 100 : 0)) }}
      />
    </svg>
  );
}

/** One index moved by mouse, finger or arrow keys. */
function useScrub(count: number, onChange: (index: number | null) => void) {
  const at = useRef(count - 1);
  const move = (e: PointerEvent<SVGSVGElement>) => {
    const box = e.currentTarget.getBoundingClientRect();
    at.current = clamp(Math.floor(((e.clientX - box.left) / box.width) * count), 0, count - 1);
    onChange(at.current);
  };
  const off = () => onChange(null);
  return {
    tabIndex: 0,
    onPointerMove: move,
    onPointerDown: move,
    onPointerLeave: off,
    onPointerCancel: off,
    onBlur: off,
    onKeyDown: (e: KeyboardEvent) => {
      const step = e.key === "ArrowLeft" ? -1 : e.key === "ArrowRight" ? 1 : 0;
      if (!step) return;
      e.preventDefault();
      at.current = clamp(at.current + step, 0, count - 1);
      onChange(at.current);
    },
  };
}

function useWidth() {
  const ref = useRef<SVGSVGElement>(null);
  const [width, setWidth] = useState(0);
  useEffect(() => {
    if (!ref.current) return;
    const observer = new ResizeObserver(([entry]) => setWidth(entry.contentRect.width));
    observer.observe(ref.current);
    return () => observer.disconnect();
  }, []);
  return [ref, width] as const;
}

/** Fourteen days in 52 pixels. Days without a reading are crossed by a dashed line. */
export function Spark({ values, label, onHover }: { values: (number | null)[]; label: string; onHover(index: number | null): void }) {
  const id = useId();
  const [ref, width] = useWidth();
  const [hover, setHover] = useState<number | null>(null);
  const scrub = useScrub(values.length, (i) => {
    setHover(i);
    onHover(i);
  });
  const real = values.filter((v): v is number => v !== null);
  const H = 52;
  const lo = Math.min(...real);
  const span = Math.max(...real) - lo || 1;
  const x = (i: number) => ((i + 0.5) / values.length) * width;
  const y = (v: number) => H - 8 - ((v - lo) / span) * (H - 20);

  const runs: number[][] = [];
  values.forEach((v, i) => {
    if (v === null) return;
    if (i > 0 && values[i - 1] !== null) runs[runs.length - 1].push(i);
    else runs.push([i]);
  });
  let mark = hover ?? values.length - 1;
  if (hover === null) while (mark > 0 && values[mark] === null) mark--;
  const marked = values[mark];

  return (
    <svg ref={ref} className="spark" viewBox={`0 0 ${width || 1} ${H}`} role="img" aria-label={label} {...scrub}>
      <defs>
        <linearGradient id={`${id}a`} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="var(--orange)" stopOpacity=".3" /><stop offset="1" stopColor="var(--orange)" stopOpacity="0" />
        </linearGradient>
        <radialGradient id={`${id}g`}>
          <stop offset="0" stopColor="var(--orange)" stopOpacity=".35" /><stop offset="1" stopColor="var(--orange)" stopOpacity="0" />
        </radialGradient>
      </defs>
      {width > 0 && real.length > 0 && (
        <>
          {runs.slice(1).map((run, i) => {
            const from = runs[i][runs[i].length - 1];
            return <line key={`gap${run[0]}`} x1={x(from)} y1={y(values[from]!)} x2={x(run[0])} y2={y(values[run[0]]!)} stroke="var(--orange)" strokeOpacity=".5" strokeWidth="1.5" strokeDasharray="3 5" />;
          })}
          {runs.map((run) => {
            const line = run.map((i) => `${x(i).toFixed(1)},${y(values[i]!).toFixed(1)}`).join(" ");
            return run.length === 1 ? (
              <circle key={run[0]} cx={x(run[0])} cy={y(values[run[0]]!)} r="2" fill="var(--orange)" />
            ) : (
              <g key={run[0]}>
                <polygon points={`${x(run[0])},${H} ${line} ${x(run[run.length - 1])},${H}`} fill={`url(#${id}a)`} />
                <polyline points={line} fill="none" stroke="var(--orange)" strokeWidth="2.25" strokeLinejoin="round" strokeLinecap="round" />
              </g>
            );
          })}
          {marked !== null && marked !== undefined && (
            <>
              <circle cx={x(mark)} cy={y(marked)} r="12" fill={`url(#${id}g)`} />
              <circle cx={x(mark)} cy={y(marked)} r="4" fill="var(--card)" stroke="var(--orange)" strokeWidth="2" />
            </>
          )}
        </>
      )}
    </svg>
  );
}

const GAP_MS = 20 * 60_000;

/**
 * One reading through a whole day, filling the box it is given. Stretches
 * the watch didn't measure are crossed by a dashed line.
 */
export function DayCurve({ points, start, end, label, onHover }: {
  points: [number, number][]; start: number; end: number; label: string; onHover(at: number | null): void;
}) {
  const id = useId();
  const ref = useRef<SVGSVGElement>(null);
  const [box, setBox] = useState({ w: 0, h: 0 });
  const [at, setAt] = useState<number | null>(null);
  useEffect(() => {
    if (!ref.current) return;
    const observer = new ResizeObserver(([entry]) => setBox({ w: entry.contentRect.width, h: entry.contentRect.height }));
    observer.observe(ref.current);
    return () => observer.disconnect();
  }, []);
  const LEFT = 30;
  const floor = box.h - 20;
  const steps = 288;
  const scrub = useScrub(steps, (i) => {
    const ms = i === null ? null : start + Math.min(1, Math.max(0, (((i + 0.5) / steps) * box.w - LEFT) / (box.w - LEFT))) * (end - start);
    setAt(ms);
    onHover(ms);
  });
  const values = points.map((p) => p[1]);
  const step = Math.max(...values) - Math.min(...values) > 90 ? 40 : 20;
  const lo = Math.floor((Math.min(...values) - 4) / step) * step;
  const hi = Math.max(lo + step, Math.ceil((Math.max(...values) + 2) / step) * step);
  const x = (ms: number) => LEFT + ((ms - start) / (end - start)) * (box.w - LEFT - 6);
  const y = (v: number) => 8 + (1 - (v - lo) / (hi - lo)) * (floor - 8);
  const runs: [number, number][][] = [];
  points.forEach((p, i) => {
    if (i > 0 && p[0] - points[i - 1][0] <= GAP_MS) runs[runs.length - 1].push(p);
    else runs.push([p]);
  });
  const last = points[points.length - 1];
  const near = at === null ? last : points.reduce((best, p) => (Math.abs(p[0] - at) < Math.abs(best[0] - at) ? p : best), last);
  const measured = at === null || Math.abs(near[0] - at) <= GAP_MS;

  return (
    <svg ref={ref} className="day-curve" role="img" aria-label={label} {...scrub}>
      <defs>
        <linearGradient id={`${id}a`} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="var(--orange)" stopOpacity=".28" /><stop offset="1" stopColor="var(--orange)" stopOpacity="0" />
        </linearGradient>
        <radialGradient id={`${id}g`}>
          <stop offset="0" stopColor="var(--orange)" stopOpacity=".35" /><stop offset="1" stopColor="var(--orange)" stopOpacity="0" />
        </radialGradient>
      </defs>
      {box.w > 0 && box.h > 40 && (
        <>
          {Array.from({ length: (hi - lo) / step + 1 }, (_, i) => lo + i * step).map((v) => (
            <g key={v}>
              <line x1={LEFT} x2={box.w} y1={y(v)} y2={y(v)} stroke="var(--line)" />
              <text x={LEFT - 7} y={y(v) + 4} textAnchor="end" direction="ltr">{v}</text>
            </g>
          ))}
          {[0, 6, 12, 18].map((h) => <text key={h} x={x(start + h * 3_600_000)} y={box.h - 4} textAnchor={h ? "middle" : "start"} direction="ltr">{hhmm(start + h * 3_600_000)}</text>)}
          {runs.slice(1).map((run, i) => {
            const from = runs[i][runs[i].length - 1];
            return <line key={run[0][0]} x1={x(from[0])} y1={y(from[1])} x2={x(run[0][0])} y2={y(run[0][1])} stroke="var(--orange)" strokeOpacity=".5" strokeWidth="1.5" strokeDasharray="3 5" />;
          })}
          {runs.map((run) => {
            const line = run.map((p) => `${x(p[0]).toFixed(1)},${y(p[1]).toFixed(1)}`).join(" ");
            return (
              <g key={run[0][0]}>
                <polygon points={`${x(run[0][0])},${floor} ${line} ${x(run[run.length - 1][0])},${floor}`} fill={`url(#${id}a)`} />
                <polyline points={line} fill="none" stroke="var(--orange)" strokeWidth="2" strokeLinejoin="round" strokeLinecap="round" />
              </g>
            );
          })}
          {at !== null && <line x1={x(at)} x2={x(at)} y1={8} y2={floor} stroke="var(--accent-text)" strokeOpacity=".6" />}
          {measured && (
            <>
              <circle cx={x(near[0])} cy={y(near[1])} r="12" fill={`url(#${id}g)`} />
              <circle cx={x(near[0])} cy={y(near[1])} r="4" fill="var(--card)" stroke="var(--orange)" strokeWidth="2" />
            </>
          )}
        </>
      )}
    </svg>
  );
}

export type Stage = "deep" | "light" | "rem" | "awake";
export type Segment = [number, number, Stage];
const LANES: { key: Stage; label: string }[] = [
  { key: "awake", label: "ערות" }, { key: "rem", label: "REM" }, { key: "light", label: "קלה" }, { key: "deep", label: "עמוקה" },
];
const hhmm = (ms: number) => new Date(ms).toLocaleTimeString("he-IL", { hour: "2-digit", minute: "2-digit" });

/** The night as it happened: a lane per stage, time from left to right. */
export function Hypnogram({ segments, laneHeight: LANE = 34, onHover }: { segments: Segment[]; laneHeight?: number; onHover(text: ReactNode | null): void }) {
  const [ref, width] = useWidth();
  const [at, setAt] = useState<number | null>(null);
  const start = segments[0][0];
  const end = segments[segments.length - 1][1];
  const H = LANE * 4 + 24;
  const right = Math.max(0, width - 56);
  const x = (ms: number) => ((ms - start) / (end - start)) * right;
  const lane = (s: Stage) => LANES.findIndex((l) => l.key === s);
  const steps = 200;
  const scrub = useScrub(steps, (i) => {
    if (i === null) {
      setAt(null);
      return onHover(null);
    }
    const ms = start + (Math.min(1, ((i + 0.5) / steps) * (width / (right || 1)))) * (end - start);
    const hit = segments.find((s) => ms >= s[0] && ms <= s[1]);
    setAt(ms);
    onHover(hit ? <>{LANES[lane(hit[2])].label}, {hhmm(hit[0])} עד {hhmm(hit[1])}</> : null);
  });
  const hours: number[] = [];
  const first = new Date(start);
  first.setMinutes(0, 0, 0);
  for (let t = first.getTime() + 3_600_000; t < end; t += 3_600_000) hours.push(t);
  const every = width < 480 ? 2 : 1;

  return (
    <svg ref={ref} className="hypno" viewBox={`0 0 ${width || 1} ${H}`} height={H} role="img" aria-label={`שלבי השינה מ־${hhmm(start)} עד ${hhmm(end)}`} {...scrub}>
      {width > 0 && (
        <>
          {LANES.map((l, i) => (
            <g key={l.key}>
              <line x1={0} x2={right} y1={i * LANE + LANE / 2} y2={i * LANE + LANE / 2} stroke="var(--line)" />
              <text x={width} y={i * LANE + LANE / 2 + 4} textAnchor="start" direction="rtl">{l.label}</text>
            </g>
          ))}
          {segments.slice(1).map((s, i) => (
            <line key={s[0]} x1={x(s[0])} x2={x(s[0])} y1={lane(segments[i][2]) * LANE + LANE / 2} y2={lane(s[2]) * LANE + LANE / 2} stroke="var(--muted)" strokeOpacity=".45" />
          ))}
          {segments.map((s) => (
            <rect key={s[0]} x={x(s[0])} y={lane(s[2]) * LANE + LANE * 0.2} width={Math.max(2, x(s[1]) - x(s[0]))} height={LANE * 0.6} rx="5" fill={`var(--stage-${s[2]})`} />
          ))}
          {hours.filter((_, i) => i % every === 0).map((t) => (
            <text key={t} x={x(t)} y={H - 5} textAnchor="middle" direction="ltr">{hhmm(t)}</text>
          ))}
          {at !== null && <line x1={x(at)} x2={x(at)} y1={0} y2={LANE * 4} stroke="var(--accent-text)" strokeWidth="1.5" />}
        </>
      )}
    </svg>
  );
}
