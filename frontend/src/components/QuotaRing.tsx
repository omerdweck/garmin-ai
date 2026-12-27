/**
 * This month's AI quota, as a ring beside the send button that fills as it is
 * used. A tap opens the numbers: tokens used, tokens left and when it renews.
 *
 * The figures come from the worker (the public process can't read usage), so
 * they are asked for like an answer. `answers` changes when one arrives, and
 * the ring is read again. If reading fails the ring keeps what it showed, or
 * stays away: the conversation matters more than its meter.
 */

import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { LoggedOutError, settingsApi, waitForJob, type Quota } from "../api";
import { Sheet } from "./Sheet";
import "./quota.css";

const RADIUS = 9;
const LENGTH = 2 * Math.PI * RADIUS;
const WARN_AT = 80;

const tokens = (n: number) => n.toLocaleString("he-IL");

export function QuotaRing({ answers, onLoggedOut }: { answers: number; onLoggedOut(): void }) {
  const [quota, setQuota] = useState<Quota | null>(null);
  const [open, setOpen] = useState(false);

  useEffect(() => {
    let gone = false;
    (async () => {
      try {
        const { job } = await settingsApi.usage();
        const result = await waitForJob(job, 30_000);
        if (!gone && result.usage) setQuota(result.usage);
      } catch (err) {
        if (!gone && err instanceof LoggedOutError) onLoggedOut();
      }
    })();
    return () => { gone = true; };
  }, [answers]); // eslint-disable-line react-hooks/exhaustive-deps

  if (!quota || quota.blocked) return null;
  const share = quota.limit ? Math.min(100, Math.round((quota.used / quota.limit) * 100)) : 100;
  const warn = share >= WARN_AT ? " warn" : "";
  const [, month, day] = quota.renews.split("-").map(Number);
  return (
    <>
      <button type="button" className="quota-ring" aria-haspopup="dialog" aria-label={`נוצלו ${share}% מהמכסה החודשית. לפירוט`} onClick={() => setOpen(true)}>
        <svg width="24" height="24" viewBox="0 0 24 24" aria-hidden="true">
          <circle className="track" cx="12" cy="12" r={RADIUS} />
          {share > 0 && <circle className={`value${warn}`} cx="12" cy="12" r={RADIUS} strokeDasharray={LENGTH} strokeDashoffset={LENGTH * (1 - share / 100)} />}
        </svg>
      </button>
      {/* Outside the input row, whose styles are for its own buttons. */}
      {open && createPortal(
        <Sheet title="המכסה החודשית שלך" sub={`נוצלו ${share}%. מתחדשת ב־${day}.${month}.`} narrow onClose={() => setOpen(false)}>
          <div className="quota-details">
            <div className="quota-numbers">
              <div><strong>{tokens(quota.used)}</strong><span>טוקנים בשימוש</span></div>
              <div><strong>{tokens(quota.left)}</strong><span>טוקנים נשארו</span></div>
            </div>
            <div className="quota-bar" aria-hidden="true"><span className={warn.trim()} style={{ width: `${share}%` }} /></div>
            <p>מתוך {tokens(quota.limit)} טוקנים לחודש.</p>
            <p className="quota-note">
              טוקנים הם יחידות הטקסט שה־AI קורא וכותב. שיחות עם המאמן, סיכומים והודעות אוטומטיות נספרים במכסה. המספרים הם הערכה.
            </p>
          </div>
        </Sheet>,
        document.body,
      )}
    </>
  );
}
