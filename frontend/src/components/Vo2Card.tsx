import { useCallback, useState } from "react";
import { Chart, type Palette } from "../charts/Chart";
import { nearestDay, vo2Trend, type Point } from "../charts/healthCharts";
import { useWide } from "../hooks/useWide";
import { Card } from "./ui";

const dayOf = (iso: string) => new Date(`${iso}T00:00:00`).toLocaleDateString("he-IL", { day: "numeric", month: "short", year: "numeric" });

/** VO2max over the last year, whatever period the page shows. It sits under the heart rate. */
export function Vo2Card({ days, className }: { days: Point[]; className?: string }) {
  const wide = useWide();
  const build = useCallback((p: Palette) => vo2Trend(p, days, p.orange), [days]);
  const [at, setAt] = useState<number | null>(null);
  const point = at === null ? days[days.length - 1] : nearestDay(days, at);
  return (
    <Card
      title="VO2max" icon="lungs" id="health-vo2" className={className} explain="vo2max" caption="השנה האחרונה"
      read={<><b className="num">{point[1]}</b><span className="sub">{at === null ? "עכשיו" : dayOf(point[0])}</span></>}
    >
      <Chart build={build} height={wide ? "fill" : 150} onPointer={(_, ms) => setAt(ms)} label="VO2max לאורך השנה" />
    </Card>
  );
}
