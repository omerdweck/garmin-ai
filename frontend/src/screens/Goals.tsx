import { useCallback, useState } from "react";
import { Chart, type Palette } from "../charts/Chart";
import { clock, nearestDay, raceTrend, vo2Trend, type Point } from "../charts/healthCharts";
import { GoalRace, type Race as GoalRaceData } from "../components/GoalRace";
import { Icon } from "../components/icons";
import { Card, EmptyState, PageHeader, RETRY } from "../components/ui";
import { WeekStrip, type WeekDay } from "../components/WeekStrip";
import { useApi } from "../hooks/useApi";
import { useBoard } from "../hooks/useBoard";
import { useWide } from "../hooks/useWide";
import { useNav } from "../nav";
import { tg } from "../telegram";
import { sportOf } from "../sports";
import "./goals.css";

/* The goal race, how this week is going, Garmin's predictions, VO2max and the plans. */

type Race = { key: string; label: string; days: Point[]; now: number; before: number };
type Goals = {
  goal_race: GoalRaceData | null;
  races: Race[]; vo2max: Point[]; week: WeekDay[]; plans: { discipline: string; updated: string }[];
};

const shortDate = (iso: string) => new Date(`${iso}T00:00:00`).toLocaleDateString("he-IL", { day: "numeric", month: "short", year: "numeric" });

function WeekCard({ week }: { week: WeekDay[] }) {
  const planned = week.reduce((a, d) => a + d.planned.length, 0);
  const done = week.reduce((a, d) => a + d.done.length, 0);
  const minutes = week.reduce((a, d) => a + d.done.reduce((m, w) => m + w.minutes, 0), 0);
  return (
    <Card id="goals-week" title="השבוע" icon="calendarCheck" className="goals-week">
      <WeekStrip week={week} />
      <div className="numbers three" style={{ marginTop: 14 }}>
        <div className="glass-tile"><div className="big num">{done}</div><div className="sub">אימונים בוצעו</div></div>
        <div className="glass-tile"><div className="big num">{planned}</div><div className="sub">מתוכננים בלו״ז</div></div>
        <div className="glass-tile"><div className="big"><span className="num">{(minutes / 60).toFixed(1)}</span> <small>ש׳</small></div><div className="sub">זמן אימון</div></div>
      </div>
    </Card>
  );
}

function RaceCard({ race }: { race: Race }) {
  const wide = useWide();
  const build = useCallback((p: Palette) => raceTrend(p, race.days, p.orange), [race]);
  const [at, setAt] = useState<number | null>(null);
  const point = at === null ? null : nearestDay(race.days, at);
  const diff = race.now - race.before;
  return (
    <Card
      title={race.label} className="race-forecast" explain="race"
      caption={Math.abs(diff) < 1 ? "כמו לפני 3 חודשים" : `${clock(Math.abs(diff))} ${diff < 0 ? "מהר" : "לאט"} יותר מלפני 3 חודשים`}
      read={<><b className="num">{clock(point?.[1] ?? race.now)}</b><span className="sub">{point ? shortDate(point[0]) : "תחזית היום"}</span></>}
    >
      <Chart build={build} height={wide ? "fill" : 110} onPointer={(_, ms) => setAt(ms)} label={`תחזית ${race.label} לאורך השנה`} />
    </Card>
  );
}

function Vo2Card({ days }: { days: Point[] }) {
  const wide = useWide();
  const build = useCallback((p: Palette) => vo2Trend(p, days, p.orange), [days]);
  const [at, setAt] = useState<number | null>(null);
  const point = at === null ? days[days.length - 1] : nearestDay(days, at);
  return (
    <Card
      title="VO2max" icon="lungs" id="goals-vo2" className="goals-vo2" explain="vo2max"
      read={<><b className="num">{point[1]}</b><span className="sub">{at === null ? "עכשיו" : shortDate(point[0])}</span></>}
    >
      <Chart build={build} height={wide ? "fill" : 150} onPointer={(_, ms) => setAt(ms)} label="VO2max לאורך השנה" />
    </Card>
  );
}

function Plans({ plans }: { plans: Goals["plans"] }) {
  const nav = useNav();
  return (
    <section className="card goals-plans" id="goals-plans">
      <h2 className="ct"><Icon name="bars" size={19} />תוכניות פעילות</h2>
      {plans.map((p) => (
        <span key={p.discipline} className="icon-inline">
          <Icon name={sportOf(p.discipline).icon} size={19} />{sportOf(p.discipline).label}<span className="sub">עודכנה {shortDate(p.updated)}</span>
        </span>
      ))}
      {!plans.length && (
        <>
          <span className="sub">אין עדיין. אפשר לספר למאמן על היעד, והוא יבנה תוכנית.</span>
          <button type="button" className="btn" onClick={() => (tg ? tg.close() : nav.openCoach())}>לשיחה עם המאמן</button>
        </>
      )}
    </section>
  );
}

export function Goals() {
  const { data, error } = useApi<Goals>("/api/goals");
  const board = useBoard("goals");
  return (
    <>
      <PageHeader title="יעדים" subtitle="התחרות הבאה, השבוע והתחזיות של Garmin." />
      <div className={`${board} goals`}>
        {error && !data && <EmptyState card icon="alert" title="הנתונים לא נטענו" text="בדרך כלל זה חולף תוך רגע." action={RETRY} />}
        {!data && !error && <><div className="skeleton" style={{ height: 300 }} /><div className="skeleton" style={{ height: 200 }} /></>}
        {data && (
          <>
            <GoalRace race={data.goal_race} />
            <WeekCard week={data.week} />
            {data.vo2max.length > 0 && <Vo2Card days={data.vo2max} />}
            {data.races.length > 0 && <div className="forecasts">{data.races.map((race) => <RaceCard key={race.key} race={race} />)}</div>}
            <Plans plans={data.plans} />
          </>
        )}
      </div>
    </>
  );
}
