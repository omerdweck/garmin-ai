/**
 * The muscle map: a figure from the front and the back, each muscle as
 * orange as it was worked, and the exercises behind it. Tapping a muscle
 * points at the exercises that trained it.
 */

import { useMemo, useState, type CSSProperties } from "react";
import { useGender } from "../gender";
import { Explain } from "./Explain";

export type MuscleSummary = {
  sets: number;
  unknown_sets: number;
  muscles: { muscle: string; sets: number; reps: number }[];
  exercises: { exercise: string; muscle: string; sets: number; reps: number }[];
};

type Pt = [number, number];
type Side = "front" | "back";

// Half a body as points (distance from the midline, height), smoothed and
// mirrored. The female figure is the same anatomy, re-proportioned.
const BODY = {
  skin: [[0, 50], [9, 50], [10, 62], [24, 70], [44, 76], [58, 84], [65, 100], [65, 122], [68, 142], [73, 162], [78, 186], [81, 206], [85, 220], [87, 234], [82, 247], [75, 244], [73, 228], [71, 213], [65, 191], [58, 168], [55, 152], [51, 134], [48, 119], [46, 136], [40, 164], [38, 186], [43, 210], [47, 236], [48, 265], [45, 296], [39, 322], [39, 336], [41, 356], [37, 381], [29, 404], [33, 417], [25, 424], [14, 420], [16, 404], [14, 372], [14, 346], [15, 325], [10, 292], [4, 252], [0, 240]],
  front: {
    chest: [[[2, 89], [20, 83], [41, 90], [46, 103], [38, 117], [20, 121], [3, 115]]],
    shoulders: [[[46, 81], [57, 86], [63, 101], [60, 116], [52, 111], [47, 97]]],
    biceps: [[[52, 118], [60, 121], [64, 138], [62, 154], [56, 149], [51, 133]]],
    forearm: [[[58, 159], [67, 157], [74, 181], [78, 206], [73, 208], [65, 188]]],
    abs: [[[2, 125], [15, 126], [17, 134], [15, 143], [2, 144]], [[2, 147], [15, 147], [16, 155], [15, 164], [2, 165]], [[2, 168], [15, 168], [15, 178], [14, 187], [2, 188]], [[2, 191], [14, 191], [12, 208], [2, 226]]],
    obliques: [[[21, 127], [41, 122], [39, 148], [35, 180], [39, 204], [26, 212], [18, 200], [19, 160]]],
    quads: [[[28, 222], [44, 230], [46, 264], [41, 298], [34, 306], [30, 272], [26, 242]], [[13, 230], [23, 236], [28, 272], [29, 304], [21, 300], [14, 280], [9, 254]], [[13, 290], [21, 304], [24, 317], [17, 320], [13, 308]]],
    shin: [[[21, 340], [31, 338], [34, 362], [28, 394], [21, 392], [18, 364]]],
  },
  back: {
    traps: [[[1, 58], [9, 64], [34, 77], [27, 93], [12, 117], [1, 132]]],
    shoulders: [[[42, 80], [57, 86], [63, 101], [60, 115], [50, 106], [38, 92]]],
    lats: [[[14, 120], [30, 96], [46, 108], [46, 130], [38, 160], [23, 180], [7, 170], [3, 140]]],
    lower: [[[2, 175], [18, 185], [20, 202], [2, 211]]],
    triceps: [[[51, 116], [60, 119], [66, 138], [64, 154], [56, 149], [50, 133]]],
    forearm: [[[58, 159], [67, 157], [74, 181], [78, 206], [73, 208], [65, 188]]],
    glutes: [[[2, 215], [20, 207], [41, 214], [47, 235], [38, 251], [16, 253], [3, 245]]],
    hams: [[[30, 257], [46, 251], [46, 280], [40, 311], [33, 314], [29, 286]], [[8, 259], [26, 258], [26, 286], [28, 314], [19, 312], [12, 286]]],
    calves: [[[28, 332], [37, 336], [40, 356], [36, 377], [30, 368]], [[16, 332], [26, 332], [27, 366], [21, 379], [15, 360]]],
  },
} as unknown as { skin: Pt[] } & Record<Side, Record<string, Pt[][]>>;

// The server's muscle groups (services/muscles.py) to regions of the figure.
const REGIONS: Record<string, string[]> = { "חזה": ["chest"], "כתפיים": ["shoulders"], "יד קדמית": ["biceps"], "יד אחורית": ["triceps"], "גב": ["traps", "lats", "lower"], "רגליים": ["quads", "hams"], "גב ורגליים": ["lats", "lower", "quads", "hams"], "שוקיים": ["calves"], "ישבן": ["glutes"], "בטן": ["abs"], "ליבה": ["abs", "obliques"] };
const NAMES: Record<string, string> = { chest: "חזה", shoulders: "כתפיים", biceps: "יד קדמית", triceps: "יד אחורית", traps: "גב עליון", lats: "גב", lower: "גב תחתון", quads: "ארבע ראשי", hams: "ירך אחורית", calves: "שוקיים", glutes: "ישבן", abs: "בטן", obliques: "אלכסונים" };

function warp(female: boolean) {
  return ([x, y]: Pt): Pt => {
    if (!female) return [x, y];
    const k: Pt[] = [[50, 0.8], [84, 0.84], [120, 0.85], [180, 0.84], [222, 1], [262, 1.02], [330, 0.94], [424, 0.9]];
    let i = k.findIndex(([a]) => a > y);
    if (i < 1) i = i < 0 ? k.length - 1 : 1;
    const [a, b] = [k[i - 1], k[i]];
    const t = Math.max(0, Math.min(1, (y - a[0]) / (b[0] - a[0])));
    // The hands keep their distance from the hips instead of scaling into them.
    return [x > 52 && y > 140 && y < 250 ? x - 8 : x * (a[1] + (b[1] - a[1]) * t), y];
  };
}

/** A closed smooth curve through the points. */
function blob(pts: Pt[]): string {
  const n = pts.length;
  const p = (i: number) => pts[(i + n) % n];
  let d = `M${p(0).map((v) => v.toFixed(1))}`;
  for (let i = 0; i < n; i++) {
    const [a, b, c, e] = [p(i - 1), p(i), p(i + 1), p(i + 2)];
    const k = 0.16;
    d += `C${(b[0] + (c[0] - a[0]) * k).toFixed(1)},${(b[1] + (c[1] - a[1]) * k).toFixed(1)} ${(c[0] - (e[0] - b[0]) * k).toFixed(1)},${(c[1] - (e[1] - b[1]) * k).toFixed(1)} ${c[0].toFixed(1)},${c[1].toFixed(1)}`;
  }
  return `${d}Z`;
}

function Figure({ side, sets, female, picked, onPick }: {
  side: Side; sets: Record<string, number>; female: boolean; picked: string | null; onPick(region: string): void;
}) {
  const { skin, muscles } = useMemo(() => {
    const w = warp(female);
    const at = (sign: number) => (pt: Pt): Pt => {
      const [x, y] = w(pt);
      return [100 + sign * x, y];
    };
    return {
      skin: blob([...BODY.skin.map(at(1)), ...BODY.skin.slice(1, -1).reverse().map(at(-1))]),
      muscles: Object.entries(BODY[side]).map(([key, shapes]) => ({
        key, d: shapes.flatMap((s) => [blob(s.map(at(1))), blob(s.map(at(-1)))]).join(" "),
      })),
    };
  }, [side, female]);
  const most = Math.max(1, ...Object.values(sets));
  const label = side === "front" ? "מלפנים" : "מאחור";
  return (
    <figure>
      <svg viewBox="4 0 192 430" role="group" aria-label={label}>
        {female && <path className="skin" d="M83 28C80 4 120 4 117 28C119 44 114 54 110 58L90 58C86 54 81 44 83 28Z" />}
        <path className="skin" d={skin} />
        <ellipse className="skin" cx="100" cy="30" rx={female ? 14.5 : 16} ry="21" />
        {muscles.map(({ key, d }) => {
          const count = sets[key];
          if (!count || !NAMES[key]) return <path key={key} className="mus" d={d} />;
          return (
            <path
              key={key} d={d} className={`mus on${picked && picked !== key ? " dim" : ""}`}
              style={{ "--t": `${Math.round(28 + (count / most) * 72)}%` } as CSSProperties}
              tabIndex={0} role="button" aria-pressed={picked === key} aria-label={`${NAMES[key]}, ${count} סטים`}
              onClick={() => onPick(key)}
              onKeyDown={(e) => {
                if (e.key !== "Enter" && e.key !== " ") return;
                e.preventDefault();
                onPick(key);
              }}
            />
          );
        })}
      </svg>
      <figcaption>{label}</figcaption>
    </figure>
  );
}

export function MuscleMap({ data }: { data: MuscleSummary }) {
  const female = useGender() === "female";
  const [picked, setPicked] = useState<string | null>(null);
  const sets: Record<string, number> = {};
  for (const m of data.muscles) for (const region of REGIONS[m.muscle] ?? []) sets[region] = (sets[region] ?? 0) + m.sets;
  const trains = (muscle: string) => picked === null || (REGIONS[muscle] ?? []).includes(picked);
  const pick = (region: string) => setPicked((p) => (p === region ? null : region));

  return (
    <>
      <div className="muscle-map">
        <div className="figs">
          <Figure side="front" sets={sets} female={female} picked={picked} onPick={pick} />
          <Figure side="back" sets={sets} female={female} picked={picked} onPick={pick} />
        </div>
        <div>
          <div className="has-explain">
          <p className="mus-read" aria-live="polite">
            {picked ? <><b>{NAMES[picked]}</b>, <span className="num">{sets[picked]}</span> סטים</> : "לחיצה על שריר מראה את התרגילים שעבדו עליו."}
          </p>
          <Explain of="muscles" />
          </div>
          <ul className="exs">
            {data.exercises.map((e) => (
              <li key={`${e.exercise}${e.muscle}`} className={trains(e.muscle) ? undefined : "dim"}>
                <span><b>{e.exercise}</b><span className="sub">{e.muscle}</span></span>
                <span><span className="num">{e.sets}</span> סטים{e.reps > 0 && <> · <span className="num">{e.reps}</span> חזרות</>}</span>
              </li>
            ))}
          </ul>
        </div>
      </div>
      <div className="scale" dir="ltr"><span>פחות סטים</span><i /><span>יותר</span></div>
      {data.unknown_sets > 0 && (
        <p className="sub" style={{ marginTop: 10 }}>השעון לא זיהה את התרגיל ב־<span className="num">{data.unknown_sets}</span> סטים, ולכן הם לא במפה.</p>
      )}
    </>
  );
}
