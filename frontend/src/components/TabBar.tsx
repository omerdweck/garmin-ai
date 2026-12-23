import type { CSSProperties } from "react";
import { hapticSelect } from "../telegram";
import { Icon, type IconName } from "./icons";

export type Tab = "today" | "workouts" | "health" | "goals" | "records" | "chat";

export const TABS: { key: Tab; label: string; icon: IconName }[] = [
  { key: "today", label: "היום", icon: "home" },
  { key: "workouts", label: "אימונים", icon: "calendarCheck" },
  { key: "health", label: "בריאות", icon: "heart" },
  { key: "goals", label: "יעדים", icon: "target" },
  { key: "records", label: "שיאים", icon: "trophy" },
];

/** The website adds the coach; inside Telegram the coach is the bot's own chat. */
export const WEB_TABS: typeof TABS = [...TABS, { key: "chat", label: "מאמן", icon: "chat" }];

/**
 * The same tabs on a wide screen (desktop.css shows one or the other), with
 * the account's buttons at the bottom. Hidden on a phone and in the Mini App.
 */
export function Sidebar({ active, onChange, tabs, onLogout, onTelegram, onSettings, onAdmin }: {
  active: Tab;
  onChange(tab: Tab): void;
  tabs: typeof TABS;
  onLogout?: () => void;
  onTelegram?: () => void;
  onSettings?: () => void;
  onAdmin?: () => void;
}) {
  const extras: [IconName, string, (() => void) | undefined][] = [
    ["gauge", "לוח ניהול", onAdmin],
    ["send", "המשך בטלגרם", onTelegram],
    ["gear", "הגדרות", onSettings],
    ["logout", "התנתקות", onLogout],
  ];
  return (
    <aside className="side">
      <div className="brand" aria-label="Garmin Assistant"><b>Garmin</b><span>Assistant</span></div>
      <nav className="side-nav" aria-label="לשוניות">
        <span className="side-knob" style={{ "--i": Math.max(0, tabs.findIndex((t) => t.key === active)) } as CSSProperties} aria-hidden="true" />
        {tabs.map((tab) => (
          <button key={tab.key} aria-current={active === tab.key ? "page" : undefined} onClick={() => onChange(tab.key)}>
            <Icon name={tab.icon} size={22} stroke={1.8} />
            {tab.label}
          </button>
        ))}
      </nav>
      {extras.some(([, , run]) => run) && (
        <div className="side-end">
          {extras.map(([icon, label, run]) => run && (
            <button key={label} onClick={run}><Icon name={icon} size={19} stroke={1.8} />{label}</button>
          ))}
        </div>
      )}
    </aside>
  );
}

export function TabBar({ active, onChange, tabs = TABS }: { active: Tab; onChange(tab: Tab): void; tabs?: typeof TABS }) {
  return (
    <nav
      className="tabbar"
      aria-label="לשוניות"
      style={{ "--i": Math.max(0, tabs.findIndex((t) => t.key === active)), "--count": tabs.length } as CSSProperties}
    >
      <span className="tabbar-knob" aria-hidden="true" />
      {tabs.map((tab) => {
        const on = active === tab.key;
        return (
          <button
            key={tab.key}
            aria-current={on ? "page" : undefined}
            onClick={() => {
              if (!on) hapticSelect();
              onChange(tab.key);
            }}
          >
            <Icon name={tab.icon} size={23} stroke={on ? 2.3 : 1.7} />
            {tab.label}
          </button>
        );
      })}
    </nav>
  );
}
