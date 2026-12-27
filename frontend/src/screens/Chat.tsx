import { Fragment, useCallback, useEffect, useLayoutEffect, useRef, useState } from "react";
import {
  chat,
  waitForJob,
  LoggedOutError,
  type CardAction,
  type ChatCard,
  type ChatMessage,
  type WorkoutCardItem,
} from "../api";
import { failureText } from "../errors";
import "./chat.css";
import "./onepage.css";
import { Icon } from "../components/icons";
import { PageHeader } from "../components/ui";
import { plain } from "../format";
import { g } from "../gender";
import { sportOf } from "../sports";
import { useWide } from "../hooks/useWide";
import { onRefresh } from "../hooks/useApi";
import { QuotaRing } from "../components/QuotaRing";
import { Rich } from "../components/Rich";
import { WorkoutSheet } from "../components/WorkoutSheet";
import { WorkoutBuilder } from "../components/WorkoutBuilder";
import { WorkoutFiles } from "../components/WorkoutFiles";

/**
 * The coach, on the website. The coach remembers one conversation, whether it
 * was held here or in Telegram, and what was said there shows here too. What is
 * said here is not sent to Telegram. Proposals the coach makes (a plan, a
 * workout, a week) wait as cards under the answer that introduced them.
 *
 * Questions and card buttons go to the worker through a queue; the page asks
 * for the answer until it comes (see waitForJob).
 */

type Pending = { id: string; text: string; failed?: string; retryable?: boolean };

const MAX_CHARS = 2000;

const POLL_MS = 4000;

/** `quote`: a notification or a workout the next question is about; sent together with it. */
export function Chat({ onLoggedOut, quote, onQuoteDone }: { onLoggedOut(): void; quote: string | null; onQuoteDone(): void }) {
  const [messages, setMessages] = useState<ChatMessage[] | null>(null);
  const [more, setMore] = useState(false);
  const [cards, setCards] = useState<ChatCard[]>([]);
  const [pending, setPending] = useState<Pending | null>(null);
  // The answer to `pending` as far as it is written.
  const [live, setLive] = useState("");
  const [draft, setDraft] = useState("");
  const [error, setError] = useState<string | null>(null);
  const list = useRef<HTMLDivElement>(null);
  const input = useRef<HTMLTextAreaElement>(null);
  const wide = useWide();
  // Beside the sidebar the conversation scrolls in its own column; on a phone, the page does.
  const scroller = () => (wide && list.current ? list.current : document.documentElement);
  // The workout beside the conversation: one that was opened, or none because it was closed.
  const [side, setSide] = useState<{ key: string; open: boolean } | null>(null);
  const [sheet, setSheet] = useState<number | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [answers, setAnswers] = useState(0); // the quota ring is read again after each
  const about = quote === null ? null : quoted(quote);
  const keepScroll = useRef<number | null>(null);

  const fail = useCallback(
    (err: unknown) => {
      if (err instanceof LoggedOutError) onLoggedOut();
      else setError("לא הצלחתי לטעון את השיחה. אפשר לרענן את הדף.");
    },
    [onLoggedOut],
  );

  /** `also` changes the screen together with the new lines, in one step. */
  const load = useCallback(async (also?: () => void) => {
    try {
      const [page, open] = await Promise.all([chat.history(), chat.cards()]);
      setMessages(page.messages);
      setMore(page.more);
      setCards(open.cards);
      setError(null);
    } catch (err) {
      fail(err);
    }
    also?.();
  }, [fail]);
  const reload = useCallback(() => load(), [load]);

  useEffect(() => {
    reload();
    // Back to the tab after answering in Telegram: show what was said there.
    const onVisible = () => document.visibilityState === "visible" && reload();
    document.addEventListener("visibilitychange", onVisible);
    const off = onRefresh(reload); // a workout changed in its sheet
    return () => {
      document.removeEventListener("visibilitychange", onVisible);
      off();
    };
  }, [reload]);

  // Live: what is said in Telegram shows up here within a few seconds.
  // Only lines newer than the last one shown are fetched, and each is kept
  // by its id, so nothing appears twice. Paused while our own question is
  // on its way (its answer comes with the reload after it) and while the
  // tab is hidden.
  const latest = useRef({ messages, pending, cards });
  latest.current = { messages, pending, cards };
  useEffect(() => {
    const timer = window.setInterval(async () => {
      const now = latest.current;
      if (document.visibilityState !== "visible" || now.pending || now.messages === null) return;
      const lastId = now.messages.length ? now.messages[now.messages.length - 1].id : 0;
      try {
        const [page, open] = await Promise.all([chat.newer(lastId), chat.cards()]);
        if (latest.current.pending) return; // a question went out meanwhile
        if (page.more) return void reload(); // far behind: start over from the newest page
        if (page.messages.length) {
          setMessages((shown) => {
            const known = new Set((shown ?? []).map((m) => m.id));
            const fresh = page.messages.filter((m) => !known.has(m.id));
            return fresh.length ? [...(shown ?? []), ...fresh] : shown;
          });
        }
        if (JSON.stringify(open.cards) !== JSON.stringify(latest.current.cards)) setCards(open.cards);
      } catch {
        // A missed beat; the next one tries again.
      }
    }, POLL_MS);
    return () => window.clearInterval(timer);
  }, [reload]);

  // New lines scroll to the bottom; older ones loaded at the top keep the place.
  useLayoutEffect(() => {
    if (keepScroll.current !== null && list.current) {
      const box = scroller();
      box.scrollTop = box.scrollHeight - keepScroll.current;
      keepScroll.current = null;
      return;
    }
    // To the very bottom of the page (past the room left for the input), and
    // again once fonts and the cards' own layout have settled - the first
    // pass alone can stop short on a fresh load.
    const toEnd = () => { scroller().scrollTop = scroller().scrollHeight; };
    toEnd();
    const frame = requestAnimationFrame(toEnd);
    void document.fonts?.ready.then(toEnd);
    return () => cancelAnimationFrame(frame);
  }, [messages, pending, cards, about]);

  // An answer that grows is followed, unless the member scrolled up to read.
  const follow = useRef(true);
  const showLive = (text: string) => {
    const box = scroller();
    follow.current = box.scrollHeight - box.scrollTop - box.clientHeight < 120;
    setLive(text);
  };
  useLayoutEffect(() => {
    if (live && follow.current) scroller().scrollTop = scroller().scrollHeight;
  }, [live]);

  // A notification brought the person here to ask about it.
  const ready = messages !== null;
  useEffect(() => {
    if (quote !== null && ready) input.current?.focus();
  }, [quote, ready]);

  async function loadOlder() {
    if (!messages?.length) return;
    try {
      const page = await chat.history(messages[0].id);
      keepScroll.current = scroller().scrollHeight - scroller().scrollTop;
      setMessages([...page.messages, ...messages]);
      setMore(page.more);
    } catch (err) {
      fail(err);
    }
  }

  async function send() {
    const question = draft.trim();
    if (!question || pending) return;
    const text = about ? `בקשר ל: _${about}_\n${question}` : question;
    setDraft("");
    onQuoteDone();
    await ask(text, () => chat.send(text), true);
  }

  /** Shows `text` as the member's line and waits for the coach's answer to `start`. */
  async function ask(text: string, start: () => Promise<{ job: string }>, retryable = false) {
    const local: Pending = { id: crypto.randomUUID(), text, retryable };
    setPending(local);
    setLive("");
    setSide(null);
    setNotice(null);
    try {
      const { job } = await start();
      const result = await waitForJob(job, undefined, showLive);
      setAnswers((n) => n + 1);
      if (!result.ok) {
        setPending({ ...local, failed: result.message ?? "משהו השתבש." });
        return;
      }
      await load(() => setPending(null)); // the stored answer takes the place of the live one
    } catch (err) {
      if (err instanceof LoggedOutError) return onLoggedOut();
      setPending({ ...local, failed: failureText(err, "ההודעה לא נשלחה. אפשר לנסות שוב.") });
    }
  }

  const proposal = (card: ChatCard) => (
    <ProposalCard key={card.key} card={card} onDone={reload} onLoggedOut={onLoggedOut} onOpen={(id) => (wide ? setSide({ key: card.key, open: true }) : setSheet(id))} onEdit={setSheet} />
  );

  if (error) return <p className="chat-empty">{error}</p>;
  if (messages === null) return <div className="skeleton" style={{ height: 320, marginTop: 12 }} />;

  // Beside the conversation only while it is about a workout: the one the
  // latest answer proposed, or the one whose card was opened. An ordinary
  // question puts it away (ask() clears `side`, and the answer comes last).
  const workouts = cards.filter((c) => c.kind !== "plan").sort((a, b) => at(b.created_at) - at(a.created_at));
  const fresh = pending ? undefined : workouts.find((c) => anchorOf(c, messages) === messages.length - 1 && !past(c));
  const beside = side ? (side.open ? workouts.find((c) => c.key === side.key) : undefined) : fresh;

  return (
    <>
    <PageHeader title="מאמן" subtitle="המאמן זוכר גם מה שנכתב בטלגרם." />
    <div className={`onepage coach-layout${beside ? " with-detail" : ""}`}>
    <section className="chat" aria-label="שיחה עם המאמן">
      <div className="chat-list" ref={list} aria-live="polite">
        {more && (
          <button className="chat-older" onClick={loadOlder}>הודעות קודמות</button>
        )}
        {messages.length === 0 && !pending && (
          <div className="chat-empty">
            <h2>המאמן שלך</h2>
            <p>אפשר לשאול על האימונים, השינה וההתאוששות, לבקש אימון לשעון או תוכנית לשבוע הקרוב.</p>
          </div>
        )}
        {cardsAt(cards, messages, -1).map(proposal)}
        {messages.map((m, i) => (
          <Fragment key={m.id}>
            {newDay(messages[i - 1], m) && <div className="chat-day">{dayLabel(m.created_at)}</div>}
            <Bubble message={m} />
            {cardsAt(cards, messages, i).map(proposal)}
          </Fragment>
        ))}
        {pending && (
          <>
            <div className="bubble mine"><Who mine />{pending.text}</div>
            {pending.failed ? (
              <div className="bubble coach failed" role="alert">
                <Who />
                {pending.failed}
                <button className="chat-retry" onClick={() => { if (pending.retryable) setDraft(pending.text); setPending(null); }}>
                  {pending.retryable ? "לנסות שוב" : "סגירה"}
                </button>
              </div>
            ) : live ? (
              // Not read out piece by piece: the finished answer is.
              <div className="bubble coach" aria-live="off" aria-busy="true"><Who /><Rich text={live} /></div>
            ) : (
              <div className="bubble coach typing" aria-label="המאמן כותב">
                <span /><span /><span />
              </div>
            )}
          </>
        )}
        {notice && <p className="pl-notice" role="status">{notice}</p>}
        <WorkoutBuilder
          disabled={!!pending}
          onBuild={(summary, request) => ask(summary, () => chat.build(request))}
          onLoggedOut={onLoggedOut}
        />
      </div>

      <form
        className="chat-input"
        onSubmit={(e) => {
          e.preventDefault();
          send();
        }}
      >
        {about && (
          <p className="chat-quote">
            <span>{about}</span>
            <button type="button" aria-label="הסרת הציטוט" onClick={onQuoteDone}><Icon name="close" size={16} /></button>
          </p>
        )}
        <textarea
          ref={input}
          value={draft}
          onChange={(e) => setDraft(e.target.value.slice(0, MAX_CHARS - (about ? about.length + 20 : 0)))}
          onKeyDown={(e) => {
            // Enter sends on a computer; Shift+Enter is a new line. On a phone
            // the keyboard's own button sends, so Enter stays a new line there.
            if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing && matchMedia("(pointer: fine)").matches) {
              e.preventDefault();
              send();
            }
          }}
          placeholder={about ? "מה לשאול על זה?" : g("כתוב למאמן…", "כתבי למאמן…", "הודעה למאמן…")}
          rows={1}
          dir={draft ? "auto" : "rtl"} // "auto" reads the empty box as left to right, placeholder included
          aria-label="הודעה למאמן"
        />
        <QuotaRing answers={answers} onLoggedOut={onLoggedOut} />
        <button type="submit" disabled={!draft.trim() || !!pending} aria-label="שליחה">
          <Icon name="send" size={20} />
        </button>
      </form>
    </section>
    {beside && <Detail card={beside} onOpen={setSheet} onClose={() => setSide({ key: beside.key, open: false })} />}
    </div>
    {sheet !== null && <WorkoutSheet id={sheet} onClose={() => setSheet(null)} onDone={setNotice} />}
    </>
  );
}

/** The proposed workout in full, beside the conversation. A click opens what can be done with it. */
function Detail({ card, onOpen, onClose }: { card: Exclude<ChatCard, { kind: "plan" }>; onOpen(id: number): void; onClose(): void }) {
  const items = card.kind === "workout" ? [card] : card.workouts;
  return (
    <aside className="card coach-detail" aria-label="האימון שהוצע">
      <div className="ch">
        <h2 className="ct"><Icon name="watch" size={20} />{items.length > 1 ? "האימונים שהוצעו" : "האימון שהוצע"}</h2>
        <button type="button" className="icon-button" aria-label="סגירת הפירוט" onClick={onClose}><Icon name="close" size={18} /></button>
      </div>
      {items.map((w) => (
        <button key={w.id} type="button" className="glass-tile detail-open" onClick={() => onOpen(w.id)}>
          <span className="ct"><Icon name={sportOf(w.sport).icon} size={18} />{w.name}</span>
          <WorkoutLine item={w} />
          <span className="proposal-body"><Rich text={w.text} /></span>
          <span className="detail-more">לשעון, עריכה או מחיקה<Icon name="chevronLeft" size={16} /></span>
        </button>
      ))}
    </aside>
  );
}

const Who = ({ mine }: { mine?: boolean }) => <span className="bubble-who">{mine ? "אני" : "מאמן"}</span>;

function Bubble({ message }: { message: ChatMessage }) {
  const mine = message.role === "user";
  return (
    <div className={`bubble ${mine ? "mine" : "coach"}`}>
      <Who mine={mine} />
      <Rich text={message.content} />
      <time className="bubble-time" dateTime={message.created_at}>{timeLabel(message.created_at)}</time>
    </div>
  );
}

// --- proposal cards ------------------------------------------------------------

const PLAN_BUTTONS: { action: CardAction; label: string }[] = [
  { action: "plan_approve", label: "אישור" },
  { action: "plan_discard", label: "ביטול" },
];

function ProposalCard({ card, onDone, onLoggedOut, onOpen, onEdit }: {
  card: ChatCard; onDone(): void; onLoggedOut(): void;
  /** Shows the workout in full: beside the conversation, or in its sheet on a phone. */
  onOpen(id: number): void;
  onEdit(id: number): void;
}) {
  const [busy, setBusy] = useState<CardAction | null>(null);
  const [result, setResult] = useState<{ ok: boolean; text: string } | null>(null);
  const [day, setDay] = useState(card.kind === "workout" ? card.day ?? card.days[0]?.date : undefined);

  async function act(action: CardAction, extra: Parameters<typeof chat.act>[1] = {}) {
    if (busy) return;
    setBusy(action);
    try {
      const { job } = await chat.act(action, extra);
      const res = await waitForJob(job);
      setResult({ ok: res.ok, text: res.message ?? "" });
      // Shown for a moment, then the card leaves with the next load.
      if (res.ok) setTimeout(onDone, 2500);
    } catch (err) {
      if (err instanceof LoggedOutError) return onLoggedOut();
      setResult({ ok: false, text: failureText(err, "הפעולה לא נשלחה. אפשר לנסות שוב.") });
    } finally {
      setBusy(null);
    }
  }

  const button = (action: CardAction, label: string, extra = {}, kind = "") => (
    <button className={`card-action ${kind}`} disabled={!!busy || !!result?.ok} onClick={() => act(action, extra)}>
      {busy === action ? "…" : label}
    </button>
  );

  return (
    <article className="card proposal">
      {card.kind === "plan" && (
        <>
          <h3 className="ct"><Icon name="bars" size={20} />{plain(card.title)}</h3>
          <div className="proposal-body"><Rich text={card.text} /></div>
          <div className="proposal-actions">
            {(card.buttons ?? PLAN_BUTTONS).map(({ action, label }, i) => (
              <Fragment key={action}>
                {button(action, label, card.proposal_id ? { proposal_id: card.proposal_id } : {}, i === 0 ? "primary" : "")}
              </Fragment>
            ))}
          </div>
        </>
      )}

      {card.kind === "workout" && (
        <>
          <button type="button" className="proposal-open" onClick={() => onOpen(card.id)}>
            <span><span className="ct"><Icon name={sportOf(card.sport).icon} size={20} />{card.name}</span><WorkoutLine item={card} /></span>
            <Icon name="chevronLeft" size={19} />
          </button>
          <label className="proposal-day">
            יום
            <select value={day} onChange={(e) => setDay(e.target.value)} disabled={!!busy || !!result?.ok}>
              {card.days.map((d) => (
                <option key={d.date} value={d.date}>{d.label}</option>
              ))}
            </select>
          </label>
          <div className="proposal-actions">
            {card.can_send && button("workout_send", "שליחה לשעון", { workout_id: card.id, day }, "primary")}
            {button("workout_save", "שמירה בלו״ז", { workout_id: card.id, day }, card.can_send ? "" : "primary")}
            {button("workout_discard", "לא צריך", { workout_id: card.id })}
          </div>
          <div className="proposal-actions">
            <button type="button" className="card-action" onClick={() => onEdit(card.id)}>עריכה</button>
            <WorkoutFiles id={card.id} files={card.files} />
          </div>
        </>
      )}

      {card.kind === "week" && (
        <>
          <h3 className="ct"><Icon name="calendar" size={20} />{plain(card.title)}</h3>
          <ul className="proposal-week">
            {card.workouts.map((w) => (
              <li key={w.id}>
                <button type="button" className="proposal-open" onClick={() => onEdit(w.id)}>
                  <span><span className="icon-inline"><Icon name={sportOf(w.sport).icon} size={18} />{w.name}</span><WorkoutLine item={w} /></span>
                  <Icon name="chevronLeft" size={18} />
                </button>
              </li>
            ))}
          </ul>
          <div className="proposal-actions">
            {card.workouts.some((w) => w.can_send) &&
              button("week_all", "הכול לשעון", { proposal_id: card.proposal_id }, "primary")}
            {button("week_keep", "שמירה בלו״ז", { proposal_id: card.proposal_id },
              card.workouts.some((w) => w.can_send) ? "" : "primary")}
            {button("week_drop", "ביטול", { proposal_id: card.proposal_id })}
          </div>
          {busy === "week_all" && <p className="proposal-note">האימונים נשלחים ל־Garmin אחד אחרי השני. זה לוקח כמה שניות לכל אימון.</p>}
        </>
      )}

      {result && (
        <p className={`proposal-result ${result.ok ? "ok" : "bad"}`} role="status">
          <Rich text={plain(result.text)} />
        </p>
      )}
    </article>
  );
}

function WorkoutLine({ item }: { item: WorkoutCardItem }) {
  const bits = [item.day && dayLabel(item.day), item.minutes && `${item.minutes} דק׳`].filter(Boolean);
  return bits.length ? <span className="proposal-meta">{bits.join(", ")}</span> : null;
}

// --- dates ---------------------------------------------------------------------

const timeFmt = new Intl.DateTimeFormat("he-IL", { hour: "2-digit", minute: "2-digit" });
const dayFmt = new Intl.DateTimeFormat("he-IL", { weekday: "long", day: "numeric", month: "long" });

/** created_at comes without a zone and is UTC. */
function asDate(iso: string): Date {
  return new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) || iso.length === 10 ? iso : `${iso}Z`);
}

function timeLabel(iso: string): string {
  return timeFmt.format(asDate(iso));
}

function dayLabel(iso: string): string {
  const d = iso.length === 10 ? new Date(`${iso}T12:00:00`) : asDate(iso);
  const today = new Date();
  const yesterday = new Date(today);
  yesterday.setDate(today.getDate() - 1);
  if (d.toDateString() === today.toDateString()) return "היום";
  if (d.toDateString() === yesterday.toDateString()) return "אתמול";
  return dayFmt.format(d);
}

// --- cards in the timeline ------------------------------------------------------
//
// A proposal sits where the coach made it, like any other line of the
// conversation: after the last message sent before it. The coach proposes
// in the middle of a turn (a tool call), before its reply is stored, so a
// card that falls between a question and the reply to it goes after the
// reply - the reply is what introduces it. Questions used to be stored only
// with their reply, so there the card came before both: a pair stored within
// a moment, right after the card, is the turn that made it. A card older than every message
// on screen (its messages are on an older page) goes first; with no
// messages at all, every card does.

function at(iso: string): number {
  return asDate(iso).getTime();
}

const STORED_TOGETHER_MS = 1000;
const LONGEST_TURN_MS = 5 * 60_000; // the server stops a turn before that

/** Index of the message each card follows; -1 for "before them all". */
function anchorOf(card: ChatCard, messages: ChatMessage[]): number {
  const t = at(card.created_at);
  let i = -1;
  while (i + 1 < messages.length && at(messages[i + 1].created_at) <= t) i++;
  const [question, reply] = [messages[i + 1], messages[i + 2]];
  if (
    question?.role === "user" && reply?.role === "assistant"
    && at(reply.created_at) - at(question.created_at) < STORED_TOGETHER_MS && at(question.created_at) - t < LONGEST_TURN_MS
  ) return i + 2;
  if (i >= 0 && messages[i].role === "user" && messages[i + 1]?.role === "assistant") i++;
  return i;
}

function cardsAt(cards: ChatCard[], messages: ChatMessage[], index: number): ChatCard[] {
  return cards
    .filter((c) => anchorOf(c, messages) === index)
    .sort((a, b) => at(a.created_at) - at(b.created_at));
}

/** Every day it was meant for is over. */
function past(card: ChatCard): boolean {
  if (card.kind === "plan") return true;
  const days = card.kind === "workout" ? [card.day] : card.workouts.map((w) => w.day);
  const now = new Date();
  const today = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
  return days.every((d) => d !== null && d < today);
}

/** The first lines of a message, without the bot's marks: enough for the coach to know what it was. */
function quoted(text: string): string {
  const line = plain(text).replace(/[*_`]/g, "").replace(/\s+/g, " ").trim();
  return line.length > 300 ? `${line.slice(0, 299)}…` : line;
}

function newDay(prev: ChatMessage | undefined, m: ChatMessage): boolean {
  return !prev || asDate(prev.created_at).toDateString() !== asDate(m.created_at).toDateString();
}
