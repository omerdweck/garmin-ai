"""From what was measured in the database to a changed week, and only after a yes."""

import json
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from sqlmodel import select

import app.tasks as tasks
from app.models.daily_metric import DailyMetric
from app.models.metric_alert import MetricBaseline
from app.models.program_review import ACCEPTED, KEPT, NOTHING, WAITING, ProgramReview
from app.models.workout_result import WorkoutResult
from app.services import coach_memory, program_review, training_program, web_chat, weekly_review, weekly_signals, workout_log, workouts
from app.services.weekly_decision import ADAPT, ADVANCE, CONTINUE, EASE, NO_INFO
from app.services.workout_changes import origin_of
from tests.test_training_program import NEXT, SUN, program

SAT = NEXT + timedelta(days=6)   # the end of week one
SECOND = NEXT + timedelta(weeks=1)


@pytest.fixture(autouse=True)
def at():
    with patch("app.core.clock._now_utc") as now:
        def _set(day, hour=18):
            now.return_value = datetime(day.year, day.month, day.day, hour, 25, tzinfo=timezone.utc)
        _set(SUN)
        yield _set


@pytest.fixture
def me(session, make_user, monkeypatch):
    user = make_user(weekly_summary_hour=20)
    monkeypatch.setattr(workout_log.settings, "admin_chat_id", user.telegram_chat_id)
    row = training_program.propose(session, user.id, program())
    training_program.approve(session, user.id, row.id)
    return user


@pytest.fixture
def metrics(session, me):
    """Eight ordinary weeks of body measurements; the race estimate can improve half way."""
    def _add(until=SAT, before=3220, now=3220, **last_days):
        for back in range(56):
            day = until - timedelta(days=back)
            usual = {"avg_hrv": 60, "resting_heart_rate": 50, "sleep_duration_minutes": 450}
            session.add(DailyMetric(
                user_id=me.id, date=day, race_predict_10k_seconds=now if back < 28 else before,
                **{**usual, **(last_days if back < 7 else {})},
            ))
        for metric, mean, std in (("avg_hrv", 60, 5), ("resting_heart_rate", 50, 2)):
            session.add(MetricBaseline(user_id=me.id, metric=metric, mean=mean, std=std, samples=40, window_start=SUN, window_end=SUN))
        session.commit()
    return _add


@pytest.fixture
def trained(session, me, make_activity):
    """What was done: every planned workout of the weeks up to `until`, and the four weeks before the program."""
    def _add(skip=(), extras=(), weeks=1, verdict="met", seconds=3000):
        for back in range(1, 6):
            for day in (1, 3, 5):
                make_activity(me, start_time=datetime.combine(NEXT - timedelta(weeks=back) + timedelta(days=day), datetime.min.time().replace(hour=7)),
                              duration_seconds=seconds, distance_meters=8000, raw_json={"activityTrainingLoad": 80})
        for week in range(weeks):
            sunday = NEXT + timedelta(weeks=week)
            for row in workouts.scheduled_between(session, me.id, sunday, sunday + timedelta(days=6)):
                if row.name in skip:
                    continue
                kind = "strength_training" if row.sport == "strength" else "running"
                a = make_activity(me, activity_type=kind, start_time=datetime.combine(row.scheduled_for, datetime.min.time().replace(hour=7)),
                                  duration_seconds=seconds, distance_meters=8000, raw_json={"activityTrainingLoad": 80})
                session.add(WorkoutResult(user_id=me.id, activity_id=a.id, workout_id=row.id, method="garmin", verdict=verdict, rules_version=1))
            for day, sport in extras:
                a = make_activity(me, activity_type=sport, activity_name="Extra", start_time=datetime.combine(sunday + timedelta(days=day), datetime.min.time().replace(hour=7)),
                                  duration_seconds=2400, distance_meters=None, raw_json={"activityTrainingLoad": 20})
                session.add(WorkoutResult(user_id=me.id, activity_id=a.id, workout_id=None, method="none", verdict=None, rules_version=1))
        session.commit()
    return _add


def saturday(session, user, at, day=SAT):
    at(day)
    active = training_program.active(session, user.id)
    week, rows = weekly_review.prepare_week(session, user, active)
    return program_review.review(session, active, week, rows)


def names(session, user, sunday=SECOND):
    return [r.name for r in workouts.scheduled_between(session, user.id, sunday, sunday + timedelta(days=6))]


def by_name(session, user, name, sunday=SECOND):
    return next(r for r in workouts.scheduled_between(session, user.id, sunday, sunday + timedelta(days=6)) if r.name == name)


def test_a_steady_week_goes_on_without_a_question(session, me, metrics, trained, at):
    metrics()
    trained()
    row = saturday(session, me, at)
    assert (row.decision, row.reason, row.status) == (CONTINUE, "steady", NOTHING)
    assert "ממשיכים" in row.text and web_chat.pending_cards(session, me.id) == []


def test_without_measurements_it_says_so(session, me, trained, at):
    trained()
    assert saturday(session, me, at).decision == NO_INFO


def test_progress_is_a_proposal_and_changes_nothing_until_yes(session, me, metrics, trained, at):
    metrics(now=3150)
    trained()
    row = saturday(session, me, at)
    assert (row.decision, row.status) == (ADVANCE, WAITING)
    assert "53:40" in row.text and "52:30" in row.text and "50:00" in row.text
    key = by_name(session, me, "Intervals")
    before = key.spec
    assert before["steps"][1]["steps"][0]["target"]["low"] == 285

    assert program_review.accept(session, me.id, row.id) == []
    session.refresh(key)
    assert key.spec["steps"][1]["steps"][0]["target"]["low"] == 280 and key.spec["date"] == before["date"]
    assert origin_of(session, key)["origin"] == ["changed_with_coach"]
    assert program_review.accept(session, me.id, row.id) is None  # answered already
    # The week after starts from there.
    third = training_program.regular_week(training_program.active(session, me.id), SECOND + timedelta(weeks=1))
    assert third[0]["spec"]["steps"][1]["steps"][0]["target"]["low"] == 280


def test_keeping_the_week_keeps_it_and_the_reason_rests_two_weeks(session, me, metrics, trained, at):
    metrics(until=SAT + timedelta(weeks=2), now=3150)
    trained(weeks=1)
    row = saturday(session, me, at)
    before = [r.spec for r in workouts.scheduled_between(session, me.id, SECOND, SECOND + timedelta(days=6))]
    assert program_review.keep(session, me.id, row.id) is True
    assert [r.spec for r in workouts.scheduled_between(session, me.id, SECOND, SECOND + timedelta(days=6))] == before
    active = training_program.active(session, me.id)
    assert "progress" in program_review._turned_down(program_review._recent(session, active, SECOND + timedelta(weeks=1)))
    assert program_review._recent(session, active, SECOND + timedelta(weeks=2)) == []


def test_a_tired_body_gets_one_easier_week(session, me, metrics, trained, at):
    metrics(now=3150)
    trained(seconds=2000)  # or next week would already be the easier one
    for m in session.exec(select(DailyMetric).where(DailyMetric.date > SAT - timedelta(days=7))).all():
        m.avg_hrv, m.resting_heart_rate = 38, 62
        session.add(m)
    session.commit()
    row = saturday(session, me, at)
    assert (row.decision, row.status) == (EASE, WAITING) and row.reason.startswith("body:")
    template = training_program.active(session, me.id).template
    program_review.accept(session, me.id, row.id)
    assert by_name(session, me, "Long").spec["steps"][0]["meters"] < 8800
    assert training_program.active(session, me.id).template == template  # that week only


def test_a_tired_body_before_an_already_easy_week_is_only_told(session, me, metrics, trained, at):
    metrics(avg_hrv=38, resting_heart_rate=62)
    trained(seconds=6000)
    row = saturday(session, me, at)
    assert (row.decision, row.reason, row.status) == (CONTINUE, "easy_week_ahead", NOTHING)
    assert "קל ממילא" in row.text


def test_missing_the_same_workout_twice_asks_about_fewer(session, me, metrics, trained, at):
    metrics(until=SAT + timedelta(weeks=1))
    weekly_review_day = SAT + timedelta(weeks=1)
    at(SAT)
    weekly_review.prepare_week(session, me, training_program.active(session, me.id))
    trained(skip=("Legs",), weeks=2, verdict="unknown")
    row = saturday(session, me, at, weekly_review_day)
    assert (row.decision, row.reason) == (ADAPT, "fewer")
    program_review.accept(session, me.id, row.id)
    third = SECOND + timedelta(weeks=1)
    assert names(session, me, third) == ["Intervals", "Long"]
    active = training_program.active(session, me.id)
    assert [t["spec"]["name"] for t in active.template] == ["Intervals", "Long"]
    assert active.outline["phases"][1]["workouts_per_week"] == 2


def test_missing_once_is_not_made_up(session, me, metrics, trained, at):
    metrics()
    trained(skip=("Legs",), verdict="unknown")
    row = saturday(session, me, at)
    assert row.decision == CONTINUE and "לא עובר" in row.text
    assert names(session, me) == ["Intervals", "Legs", "Long"]


def test_an_extra_two_weeks_running_can_join_the_week(session, me, metrics, trained, at):
    metrics(until=SAT + timedelta(weeks=1))
    at(SAT)
    weekly_review.prepare_week(session, me, training_program.active(session, me.id))
    trained(weeks=2, extras=[(0, "cycling")], verdict="unknown")
    row = saturday(session, me, at, SAT + timedelta(weeks=1))
    assert (row.decision, row.reason) == (ADAPT, "include_extra")
    program_review.accept(session, me.id, row.id)
    assert "Extra" in names(session, me, SECOND + timedelta(weeks=1))
    assert len(training_program.active(session, me.id).template) == 4


def test_what_the_athlete_changed_since_is_left_alone(session, me, metrics, trained, at):
    metrics(now=3150)
    trained()
    row = saturday(session, me, at)
    key = by_name(session, me, "Intervals")
    workouts.plan_workout(session, me.id, key.id, SECOND + timedelta(days=2))
    assert program_review.accept(session, me.id, row.id) == ["Intervals"]
    session.refresh(key)
    assert key.scheduled_for == SECOND + timedelta(days=2) and key.spec["steps"][1]["steps"][0]["target"]["low"] == 285


def test_only_its_owner_answers_and_not_after_the_week(session, me, metrics, trained, at, make_user):
    metrics(now=3150)
    trained()
    row = saturday(session, me, at)
    other = make_user()
    assert program_review.accept(session, other.id, row.id) is None and program_review.keep(session, other.id, row.id) is False
    at(SECOND + timedelta(days=7))
    assert program_review.accept(session, me.id, row.id) is None


def test_the_card_on_the_website(session, me, metrics, trained, at):
    metrics(now=3150)
    trained()
    row = saturday(session, me, at)
    [card] = web_chat.pending_cards(session, me.id)
    assert [b["action"] for b in card["buttons"]] == ["review_accept", "review_keep"]
    web_chat.act_on_card(session, me.id, "review_keep", proposal_id=card["proposal_id"])
    session.refresh(row)
    assert row.status == KEPT
    with pytest.raises(web_chat.CardError):
        web_chat.act_on_card(session, me.id, "review_accept", proposal_id=card["proposal_id"])


def test_the_coach_knows_the_proposal_and_the_answer(session, me, metrics, trained, at):
    metrics(now=3150)
    trained()
    row = saturday(session, me, at)
    program_review.accept(session, me.id, row.id)
    text = coach_memory.memory_block(session, me.id)
    known = json.loads(text[text.index("{"):])["goal"]["program"]["weekly_review"]
    assert (known["decision"], known["proposal"]) == (ADVANCE, ACCEPTED)


@pytest.fixture
def sent():
    with patch("app.services.delivery.send_telegram_message") as telegram, patch.object(tasks, "_sync_before_review"):
        yield telegram


def test_the_proposal_comes_after_the_summary_with_buttons(session, me, metrics, trained, at, sent):
    metrics(now=3150)
    trained()
    at(SAT)
    tasks.saturday_review_task(me.id)
    summary, proposal = sent.call_args_list
    assert "השבוע הבא מוכן" in summary.args[1] and "הצעה לשבוע הבא" in proposal.args[1]
    data = [b.callback_data for line in proposal.kwargs["reply_markup"].inline_keyboard for b in line]
    row = session.exec(select(ProgramReview)).one()
    assert data == [f"rev:ok:{row.id}", f"rev:no:{row.id}", "talk:start"]


def test_a_broken_review_still_delivers_the_week(session, me, metrics, trained, at, sent):
    metrics()
    trained()
    at(SAT)
    with patch.object(weekly_signals, "collect", side_effect=RuntimeError):
        tasks.saturday_review_task(me.id)
    assert sent.call_count == 1 and "השבוע הבא מוכן" in sent.call_args.args[1]
    assert names(session, me) == ["Intervals", "Legs", "Long"]


def test_the_measures_of_each_sport(session, me, metrics, make_activity, at):
    at(SAT)
    for back in range(8):
        day = datetime.combine(SAT - timedelta(weeks=back, days=1), datetime.min.time())
        fresh = back < 4
        make_activity(me, activity_type="cycling", start_time=day, duration_seconds=3600, avg_heart_rate=140, raw_json={"avgPower": 210 if fresh else 200})
        make_activity(me, activity_type="lap_swimming", start_time=day, duration_seconds=1800, distance_meters=1550 if fresh else 1500)
        make_activity(me, activity_type="yoga", start_time=day, duration_seconds=3600)
        make_activity(me, activity_type="strength_training", start_time=day, exercise_sets={"exerciseSets": [
            {"weight": (105 if fresh else 100) * 1000, "repetitionCount": 5, "exercises": [{"category": "SQUAT"}]}]})

    def found(**goal):
        return [(p.name, p.direction) for p in weekly_signals.progress(session, me.id, goal, SAT)]

    assert found(sport="cycling") == [("power_per_beat", 1)]
    assert found(sport="swimming") == [("swim_speed", 1)]
    assert found(sport="strength", exercise="Barbell Back Squat") == [("best_lift", 1)]
    assert found(sport="yoga") == [] and not weekly_signals.measurable({"sport": "yoga"})
    assert found(sport="running") == []  # not one run: no trend, and no claim about one
