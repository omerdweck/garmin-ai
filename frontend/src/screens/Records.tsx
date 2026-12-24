import type { CSSProperties } from "react";
import { Icon, type IconName } from "../components/icons";
import { Card, EmptyState, PageHeader, RETRY } from "../components/ui";
import { useGender } from "../gender";
import { useApi } from "../hooks/useApi";
import { useBoard } from "../hooks/useBoard";
import { athleteSrc, useLight } from "../athletes";
import { useCountUp } from "../hooks/useCountUp";
import { useNav } from "../nav";
import { useRange } from "../range";
import { SPORTS, sportOf } from "../sports";
import "./onepage.css";

/* My year, the personal records, the next milestone, the split by sport, and the medals in order. */

type Milestone = { icon: string; text: string };
type Records = {
  personal_records: { key: string; sport: string; label: string; value: string; date: string | null }[];
  reached: (Milestone & { date: string })[];
  next: (Milestone & { progress: number; target: number })[];
  streak_weeks: number;
  streak_rule: number;
  year: {
    workouts: number; km: number; hours: number; top_sport: string | null;
    hours_by_sport: Record<string, number>; best_month: string | null; best_month_hours: number;
    longest: { name: string; minutes: number; date: string } | null;
    farthest: { name: string; km: number; date: string } | null;
  };
};

const date = (iso: string | null) => (iso ? new Date(`${iso}T00:00:00`).toLocaleDateString("he-IL", { day: "numeric", month: "short", year: "numeric" }) : "");
const monthName = (ym: string) => new Date(`${ym}-01T00:00:00`).toLocaleDateString("he-IL", { month: "long", year: "numeric" });
const n = (v: number) => v.toLocaleString("he-IL");
// The API words milestones for the bot too, with an emoji: kilometres or a workout count.
const milestoneIcon = (emoji: string): IconName => (emoji.startsWith("📏") ? "route" : "medal");

/** The year's photo shows its leading sport, where there is one that fits. */
const YEAR_PHOTO: Record<"male" | "female" | "none", Record<string, string>> = {
  male: { swimming: "photos/swim-m", strength: "athletes/lift-m", cycling: "athletes/ride-n", other: "athletes/run-m" },
  female: { swimming: "athletes/swim-f", strength: "athletes/lift-f", cycling: "athletes/ride-n", other: "athletes/run-f" },
  none: { strength: "photos/gym-n", cycling: "athletes/ride-n", other: "athletes/trail-n" },
};

function MyYear({ year }: { year: Records["year"] }) {
  const nav = useNav();
  const range = useRange();
  const gender = useGender();
  const light = useLight();
  const count = useCountUp<HTMLDivElement>();
  const set = YEAR_PHOTO[gender ?? "none"];
  const photo = set[year.top_sport ?? "other"] ?? set.other;
  return (
    <section className="card day-hero year-hero">
      <div className="hero-body" ref={count}>
        <h2 className="ct"><Icon name="trophy" size={20} />השנה שלי</h2>
        <p className="verdict">{year.top_sport ? `הכי הרבה ${sportOf(year.top_sport).label}` : "365 הימים האחרונים"}</p>
        {year.best_month && <p className="say">החודש החזק: {monthName(year.best_month)}, <span className="num">{year.best_month_hours}</span> שעות</p>}
        <div className="numbers three">
          <div className="glass-tile"><div className="big num">{n(year.workouts)}</div><div className="sub">אימונים</div></div>
          <div className="glass-tile"><div className="big num">{n(year.km)}</div><div className="sub">ק״מ</div></div>
          <div className="glass-tile"><div className="big num">{n(year.hours)}</div><div className="sub">שעות</div></div>
        </div>
        <button
          type="button" className="btn"
          onClick={() => {
            // The same year, broken down: the workouts tab in its year view.
            range.setKind("year");
            nav.openTab("workouts");
          }}
        >
          לפירוט השנה
        </button>
      </div>
      <div className="photo" aria-hidden="true"><img src={athleteSrc(photo, light)} alt="" loading="lazy"
        style={{ objectPosition: !light && photo.startsWith("photos/") ? "50% 40%" : "16% 30%" }} /></div>
    </section>
  );
}

function PersonalRecords({ data }: { data: Records }) {
  const { farthest, longest } = data.year;
  return (
    <Card title="שיאים אישיים" icon="medal" caption="השיאים ש־Garmin רשמה, בכל הזמנים." className="d7 m12 best-list">
      {data.personal_records.length ? (
        <ul className="records">
          {data.personal_records.map((r) => (
            <li key={r.key} className="glass-tile">
              <span className="ct"><Icon name={sportOf(r.sport).icon} size={18} />{r.label}</span>
              <span className="big">{/[א-ת]/.test(r.value) ? <bdi dir="rtl">{r.value}</bdi> : <bdi className="num">{r.value}</bdi>}</span>
              <span className="sub">{date(r.date)}</span>
            </li>
          ))}
        </ul>
      ) : (
        <EmptyState icon="medal" text="עוד אין שיאים. Garmin רושמת שיא אחרי ריצה, רכיבה או שחייה מהירות מכל מה שהיה." />
      )}
      {(farthest || longest) && (
        <p className="sub" style={{ marginTop: 14 }}>
          {farthest && <>האימון הרחוק השנה: <bdi>{farthest.km} ק״מ</bdi>, {date(farthest.date)}. </>}
          {longest && <>הארוך השנה: <bdi>{longest.minutes} דק׳</bdi>, {date(longest.date)}.</>}
        </p>
      )}
    </Card>
  );
}

function Next({ data }: { data: Records }) {
  return (
    <Card title="אבן הדרך הבאה" icon="target" className="d4 m12">
      {data.next.map((m) => (
        <div key={m.text} className="next-step">
          <span className="icon-inline"><Icon name={milestoneIcon(m.icon)} size={18} />{m.text}</span>
          <span className="sub">נשארו <span className="num">{n(Math.max(0, Math.round(m.target - m.progress)))}</span></span>
          <i role="progressbar" aria-valuenow={Math.round(m.progress)} aria-valuemin={0} aria-valuemax={m.target} aria-label={m.text}>
            <b style={{ "--w": `${Math.min(100, (100 * m.progress) / m.target)}%` } as CSSProperties} />
          </i>
        </div>
      ))}
      <p className="sub icon-inline" style={{ marginTop: 12 }}>
        <Icon name="flame" size={18} /><span>רצף של <span className="num">{data.streak_weeks}</span> שבועות עם {data.streak_rule} אימונים לפחות</span>
      </p>
    </Card>
  );
}

function SportSplit({ hours }: { hours: Record<string, number> }) {
  const total = Object.values(hours).reduce((a, b) => a + b, 0);
  const shown = SPORTS.filter((s) => hours[s.key] > 0).sort((a, b) => hours[b.key] - hours[a.key]);
  if (!total) return null;
  return (
    <Card title="לפי ענף" icon="bars" className="d4 m12" explain="sports">
      <div className="hbars">
        {shown.map((s) => (
          <div key={s.key} className="row">
            <Icon name={s.icon} size={22} />
            <span>{s.label}</span>
            <span className="v"><span className="num">{Math.round((100 * hours[s.key]) / total)}%</span> <small className="sub"><span className="num">{n(Math.round(hours[s.key]))}</span> ש׳</small></span>
            <i><b style={{ "--w": `${(100 * hours[s.key]) / hours[shown[0].key]}%`, "--c": s.color } as CSSProperties} /></i>
          </div>
        ))}
      </div>
    </Card>
  );
}

function Medals({ reached }: { reached: Records["reached"] }) {
  if (!reached.length) return null;
  return (
    <Card title="מדליות" icon="trophy" className="d4 m12" caption="כל מה שכבר הושג, מהחדש לישן.">
      <ol className="medals">
        {reached.map((r) => (
          <li key={`${r.text}${r.date}`}>
            <span className="medal"><Icon name={milestoneIcon(r.icon)} size={20} /></span>
            <span><b>{r.text}</b><span className="sub">{date(r.date)}</span></span>
          </li>
        ))}
      </ol>
    </Card>
  );
}

export function Records() {
  const { data, error } = useApi<Records>("/api/records");
  const board = useBoard("records");
  return (
    <>
      <PageHeader title="שיאים" subtitle="הטובים ביותר שלך, בכל ענף." />
      <div className={`${board} onepage bests`}>
        {error && !data && <EmptyState card icon="alert" title="הנתונים לא נטענו" text="בדרך כלל זה חולף תוך רגע." action={RETRY} />}
        {!data && !error && <><div className="skeleton" style={{ height: 320 }} /><div className="skeleton" style={{ height: 260 }} /></>}
        {data && (
          <>
            <MyYear year={data.year} />
            <PersonalRecords data={data} />
            {data.next.length > 0 && <Next data={data} />}
            <SportSplit hours={data.year.hours_by_sport} />
            <Medals reached={data.reached} />
          </>
        )}
      </div>
    </>
  );
}
