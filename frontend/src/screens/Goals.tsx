import { useCallback, useState } from "react";
import { Chart, type Palette } from "../charts/Chart";
import { clock, raceTrend, simpleTrend, type Point } from "../charts/healthCharts";
import { GoalRace, type Race as GoalRaceData } from "../components/GoalRace";
import { Icon } from "../components/icons";
import { BACK_TO_BOT, Card, EmptyState, PageHeader, RETRY } from "../components/ui";
import { WeekStrip, type WeekDay } from "../components/WeekStrip";
import { useApi } from "../hooks/useApi";
import { useBoard } from "../hooks/useBoard";
import { sportOf } from "../sports";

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
    <Card id="goals-week" title="השבוע" icon="calendarCheck" caption="לחיצה על יום מפרטת אותו.">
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
  const build = useCallback((p: Palette) => raceTrend(p, race.days, p.orange), [race]);
  const [at, setAt] = useState<number | null>(null);
  const point = at === null ? null : race.days[at];
  const diff = race.now - race.before;
  return (
    <Card
      title={race.label} className="m6 d6"
      caption={Math.abs(diff) < 1 ? "ללא שינוי ב־3 החודשים האחרונים" : `${clock(Math.abs(diff))} ${diff < 0 ? "מהר" : "לאט"} יותר מלפני 3 חודשים`}
      read={<><b className="num">{clock(point?.[1] ?? race.now)}</b><span className="sub">{point ? shortDate(point[0]) : "תחזית היום"}</span></>}
    >
      <Chart build={build} height={130} onPointer={setAt} label={`תחזית ${race.label} לאורך השנה`} />
    </Card>
  );
}

function Vo2Card({ days }: { days: Point[] }) {
  const build = useCallback((p: Palette) => simpleTrend(p, days, p.orange), [days]);
  const [at, setAt] = useState<number | null>(null);
  const point = (at === null ? null : days[at]) ?? days[days.length - 1];
  return (
    <Card
      title="VO2max" icon="lungs" className="d8 m12" caption="כמות החמצן המקסימלית שהגוף מנצל. Garmin מעדכנת אותה אחרי אימונים מתאימים."
      read={<><b className="num">{point[1]}</b><span className="sub">{at === null ? "עכשיו" : shortDate(point[0])}</span></>}
    >
      <Chart build={build} height={170} onPointer={setAt} label="VO2max לאורך השנה" />
    </Card>
  );
}

function Plans({ plans }: { plans: Goals["plans"] }) {
  if (!plans.length) {
    return (
      <EmptyState
        card icon="target" title="אין עדיין תוכנית פעילה"
        text="אפשר לספר למאמן על היעד, והוא יבנה תוכנית שתופיע כאן."
        action={BACK_TO_BOT}
      />
    );
  }
  return (
    <Card title="תוכניות פעילות" icon="bars" className="d4 m12">
      <ul className="list">
        {plans.map((p) => (
          <li key={p.discipline}>
            <span className="row-start"><Icon name={sportOf(p.discipline).icon} size={22} />{sportOf(p.discipline).label}</span>
            <span className="sub">עודכנה {shortDate(p.updated)}</span>
          </li>
        ))}
      </ul>
    </Card>
  );
}

export function Goals() {
  const { data, error } = useApi<Goals>("/api/goals");
  const board = useBoard("goals");
  return (
    <>
      <PageHeader title="יעדים" subtitle="התחרות הבאה, השבוע הזה והתחזיות." />
      <div className={board}>
        {error && !data && <EmptyState card icon="alert" title="הנתונים לא נטענו" text="בדרך כלל זה חולף תוך רגע." action={RETRY} />}
        {!data && !error && <><div className="skeleton" style={{ height: 300 }} /><div className="skeleton" style={{ height: 200 }} /></>}
        {data && (
          <>
            <GoalRace race={data.goal_race} />
            <WeekCard week={data.week} />
            {data.races.length > 0 && (
              <div className="section-head">
                <h2>תחזיות זמנים</h2>
                <p className="sub">הזמן ש־Garmin חוזה למרוץ היום, לאורך השנה. למעלה = מהיר יותר.</p>
              </div>
            )}
            {data.races.map((race) => <RaceCard key={race.key} race={race} />)}
            {data.vo2max.length > 0 && <Vo2Card days={data.vo2max} />}
            <Plans plans={data.plans} />
          </>
        )}
      </div>
    </>
  );
}
