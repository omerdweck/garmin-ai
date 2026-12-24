import { useEffect, useState } from "react";
import { athleteSrc, useLight } from "../athletes";
import { useGender } from "../gender";
import { reducedMotion } from "../hooks/useCountUp";
import { Icon } from "./icons";

/** One set per gender, and silhouettes when it isn't known. */
const SETS = {
  male: ["run-m", "lift-m", "swim-m", "ride-n"],
  female: ["run-f", "lift-f", "swim-f", "ride-n"],
  none: ["ride-n", "trail-n"],
};
const EVERY_MS = 6500;

/**
 * The home photo, changing by itself, with a button that stops it. The next
 * photo is only downloaded when its turn is near, and the change waits for it.
 */
export function Reel() {
  const gender = useGender();
  const light = useLight();
  const set = SETS[gender ?? "none"].map((name) => athleteSrc(`athletes/${name}`, light));
  const [still] = useState(reducedMotion);
  const [paused, setPaused] = useState(false);
  const [at, setAt] = useState(0);
  const [loaded, setLoaded] = useState<ReadonlySet<string>>(new Set());
  const current = at % set.length;
  const next = (current + 1) % set.length;
  const ready = loaded.has(set[next]);

  useEffect(() => {
    if (still || paused || !ready) return;
    const timer = window.setInterval(() => {
      if (!document.hidden) setAt((i) => i + 1);
    }, EVERY_MS);
    return () => window.clearInterval(timer);
  }, [still, paused, ready]);

  return (
    <>
      <div className="photo reel" aria-hidden="true">
        {set.map((src, i) => {
          const wanted = i === current || loaded.has(src) || (!still && i === next && loaded.has(set[current]));
          return wanted && (
            <img
              key={src} src={src} alt="" className={i === current ? "on" : undefined}
              style={{ objectPosition: "16% 30%" }}
              onLoad={() => setLoaded((l) => new Set(l).add(src))}
            />
          );
        })}
      </div>
      {!still && (
        <button type="button" className="reel-button glass" aria-pressed={paused} aria-label="עצירת התמונות המתחלפות" onClick={() => setPaused((p) => !p)}>
          <Icon name={paused ? "play" : "pause"} size={18} />
        </button>
      )}
    </>
  );
}
