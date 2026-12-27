"""The history of planned workouts: what is written, and what it answers."""

from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

import pytest
from sqlmodel import select

from app.models.workout import STATUS_SENT
from app.models.workout_change import WorkoutChange
from app.services import workouts
from app.services.workout_changes import changes_of, origin_of, version_at
from app.services.workout_schema import parse_workout

T0 = datetime(2026, 12, 20, 8, 0, tzinfo=timezone.utc)
MON, TUE = date(2026, 12, 21), date(2026, 12, 22)


@pytest.fixture
def at():
    """Freeze the clock at T0 plus some hours."""
    with patch("app.core.clock._now_utc") as now:
        def _set(hours):
            now.return_value = T0 + timedelta(hours=hours)
        _set(0)
        yield _set


def run(km=5, name="Easy", day=MON):
    workout, errors = parse_workout({
        "sport": "running", "name": name, "date": day and day.isoformat(),
        "steps": [{"kind": "interval", "end": "distance", "meters": int(km * 1000)}],
    })
    assert not errors
    return workout


def kinds(session, row):
    return [(c.kind, c.actor, c.via) for c in changes_of(session, [row.id])[row.id]]


def propose(session, user, **kw):
    row = workouts.save_workout(session, user.id, run(**kw))
    row.created_at = T0
    session.add(row)
    session.commit()
    return row


def test_every_step_of_a_workouts_life_is_written_down(session, make_user, at):
    me = make_user()
    row = propose(session, me)
    workouts.plan_workout(session, me.id, row.id, MON, via="web")
    workouts.edit_workout(session, me, row.id, run(6), via="web")
    workouts.plan_workout(session, me.id, row.id, TUE)
    workouts.discard_draft(session, me.id, row.id)

    assert kinds(session, row) == [
        ("created", "coach", "chat"), ("approved", "user", "web"), ("edited", "user", "web"),
        ("moved", "user", "bot"), ("deleted", "user", "bot"),
    ]
    edited = changes_of(session, [row.id])[row.id][2]
    assert edited.before["spec"]["steps"][0]["meters"] == 5000
    assert edited.after["spec"]["steps"][0]["meters"] == 6000


def test_saving_twice_for_the_same_day_is_one_approval(session, make_user, at):
    me = make_user()
    row = propose(session, me)
    workouts.plan_workout(session, me.id, row.id, MON)
    workouts.plan_workout(session, me.id, row.id, MON)
    assert [k for k, _, _ in kinds(session, row)] == ["created", "approved"]


def test_a_skipped_proposal_is_a_rejection(session, make_user, at):
    me = make_user()
    _, [row] = workouts.save_week(session, me.id, [run()])
    workouts.discard_draft(session, me.id, row.id)
    assert [k for k, _, _ in kinds(session, row)] == ["created", "rejected"]


def test_the_version_in_force_is_the_one_from_before_a_later_edit(session, make_user, at):
    me = make_user()
    row = propose(session, me)
    at(1)
    workouts.plan_workout(session, me.id, row.id, MON)
    at(5)
    workouts.edit_workout(session, me, row.id, run(8))
    changes = changes_of(session, [row.id])[row.id]

    assert version_at(row, changes, T0 + timedelta(minutes=30)) is None  # not approved yet
    assert version_at(row, changes, T0 + timedelta(hours=3))["spec"]["steps"][0]["meters"] == 5000
    assert version_at(row, changes, T0 + timedelta(hours=6))["spec"]["steps"][0]["meters"] == 8000


def test_a_workout_deleted_after_it_was_done_was_still_planned_then(session, make_user, at):
    me = make_user()
    row = propose(session, me)
    workouts.plan_workout(session, me.id, row.id, MON)
    at(5)
    workouts.discard_draft(session, me.id, row.id)
    changes = changes_of(session, [row.id])[row.id]
    assert version_at(row, changes, T0 + timedelta(hours=3)) is not None
    assert version_at(row, changes, T0 + timedelta(hours=6)) is None


def test_a_workout_from_before_the_log_is_read_from_its_row(session, make_user, at):
    me = make_user()
    row = propose(session, me)
    workouts.plan_workout(session, me.id, row.id, MON)
    for change in session.exec(select(WorkoutChange)).all():
        session.delete(change)
    session.commit()
    assert version_at(row, [], T0 + timedelta(hours=1))["date"] == MON.isoformat()
    # ...and once it is edited, the edit says what was there before.
    at(5)
    workouts.edit_workout(session, me, row.id, run(9))
    changes = changes_of(session, [row.id])[row.id]
    assert version_at(row, changes, T0 + timedelta(hours=1))["spec"]["steps"][0]["meters"] == 5000


# --- is it still what the coach proposed? ----------------------------------------

def test_approved_untouched(session, make_user, at):
    me = make_user()
    row = propose(session, me)
    workouts.plan_workout(session, me.id, row.id, MON)
    assert origin_of(session, row) == {"origin": ["as_proposed"], "changed": []}


def test_choosing_a_day_for_a_workout_without_one_is_not_a_change(session, make_user, at):
    me = make_user()
    row = propose(session, me, day=None)
    workouts.plan_workout(session, me.id, row.id, TUE)
    assert origin_of(session, row)["origin"] == ["as_proposed"]


@pytest.mark.parametrize("edit_first", [True, False])
def test_edited_by_hand_before_or_after_approving(session, make_user, at, edit_first):
    me = make_user()
    row = propose(session, me, km=8)
    steps = [lambda: workouts.edit_workout(session, me, row.id, run(10)),
             lambda: workouts.plan_workout(session, me.id, row.id, MON)]
    for step in steps if edit_first else reversed(steps):
        step()
    origin = origin_of(session, row)
    assert origin["origin"] == ["changed_by_athlete"]
    assert {"what": "km", "from": 8.0, "to": 10.0} in origin["changed"]


def test_approved_for_another_day(session, make_user, at):
    me = make_user()
    row = propose(session, me)
    workouts.plan_workout(session, me.id, row.id, TUE)
    origin = origin_of(session, row)
    assert origin == {"origin": ["changed_by_athlete"],
                      "changed": [{"what": "date", "from": MON.isoformat(), "to": TUE.isoformat()}]}


def test_changed_and_changed_back_is_as_proposed(session, make_user, at):
    me = make_user()
    row = propose(session, me)
    workouts.plan_workout(session, me.id, row.id, TUE)
    workouts.plan_workout(session, me.id, row.id, MON)
    assert origin_of(session, row)["origin"] == ["as_proposed"]


def test_replaced_in_conversation_after_a_change_by_hand_shows_both(session, make_user, at):
    me = make_user()
    old = propose(session, me, km=8)
    workouts.plan_workout(session, me.id, old.id, TUE)
    new = workouts.save_workout(session, me.id, run(5, day=None), replaces=old.id, reason="עייף")
    workouts.plan_workout(session, me.id, new.id, TUE)
    workouts.take_over_from_old(session, me.id, new)

    origin = origin_of(session, new)
    assert origin["origin"] == ["changed_by_athlete", "changed_with_coach"]
    assert {"what": "km", "from": 8.0, "to": 5.0} in origin["changed"]
    replaced = changes_of(session, [old.id])[old.id][-1]
    assert (replaced.kind, replaced.actor, replaced.via, replaced.reason) == ("replaced", "coach", "chat", "עייף")
    assert replaced.replaced_by == new.id


def test_removing_the_old_version_from_the_watch_is_not_a_second_change(session, make_user, at):
    me = make_user()
    old = propose(session, me)
    workouts.plan_workout(session, me.id, old.id, MON)
    old.status, old.garmin_workout_id = STATUS_SENT, 77
    session.add(old)
    session.commit()
    new = workouts.save_workout(session, me.id, run(6), replaces=old.id)
    workouts.plan_workout(session, me.id, new.id, MON)
    assert workouts.take_over_from_old(session, me.id, new) == old.id
    with patch.object(workouts, "_garmin"), patch.object(workouts, "delete_workout"):
        workouts.remove_from_watch(session, me, old.id)
    assert [k for k, _, _ in kinds(session, old)] == ["created", "approved", "replaced"]
