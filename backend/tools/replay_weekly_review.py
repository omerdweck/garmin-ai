"""
What Saturday's rules would have said on past weeks, to calibrate them.

    python -m tools.replay_weekly_review --user 4 --weeks 12 --sport running --distance 10000

Reads only: nothing is saved and nobody is written to. Prints decisions and
ratios, not the measurements behind them. Two things it can't replay: weeks
before the workout log have no approved workouts, so nothing counts as missed
or extra; and the personal baselines are today's, not those of the time.
"""

import argparse
from collections import Counter
from datetime import date, timedelta

from sqlalchemy import text
from sqlmodel import Session

from app.core import clock
from app.db.session import engine
from app.models.plan_session import week_index
from app.models.training_program import TrainingProgram
from app.services import weekly_signals
from app.services.weekly_decision import Week, decide


def replay(session: Session, user_id: int, goal: dict, weeks: int, until=None) -> list[dict]:
    today = until or clock.today()
    saturday = today - timedelta(days=(week_index(today) + 1) % 7)
    program = TrainingProgram(user_id=user_id, goal=goal, outline={}, starting_point={}, template=[],
                              starts_on=saturday - timedelta(days=7 * weeks + 6), weeks=weeks)
    lines = []
    for back in reversed(range(weeks)):
        day = saturday - timedelta(weeks=back)
        signals, _ = weekly_signals.collect(session, user_id, program, day)
        found = decide(signals, Week(signals.performed_minutes))
        lines.append({
            "saturday": day.isoformat(), "decision": found.kind, "reason": found.reason,
            "progress": {p.name: f"{p.change:+.1%}" for p in signals.progress},
            "load_ratio": round(signals.load_ratio, 2) if signals.load_ratio else None,
            "recovery_good": signals.recovery_good, "warnings": [code for code, _ in signals.body_warnings],
        })
    return lines


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--user", type=int, required=True)
    parser.add_argument("--weeks", type=int, default=12)
    parser.add_argument("--sport", default="running")
    parser.add_argument("--distance", type=int, default=10000)
    parser.add_argument("--exercise")
    parser.add_argument("--until", type=date.fromisoformat)
    args = parser.parse_args()
    goal = {"sport": args.sport, "distance_m": args.distance, **({"exercise": args.exercise} if args.exercise else {})}
    with Session(engine) as session:
        session.execute(text("SET TRANSACTION READ ONLY"))
        lines = replay(session, args.user, goal, args.weeks, args.until)
    for line in lines:
        print(line)
    print(Counter(f"{line['decision']}:{line['reason']}" for line in lines))


if __name__ == "__main__":
    main()
