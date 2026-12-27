"""Which planned workout a performed one fulfilled."""

from datetime import date

import pytest

from app.services.workout_match import Candidate, Performed, best

SUN, MON, TUE, WED, FRI, SAT = (date(2026, 12, d) for d in (20, 21, 22, 23, 25, 26))


def plan(id=1, sport="running", day=MON, km=5, minutes=None, ids=()):
    return Candidate(id, sport, day, km and km * 1000, minutes and minutes * 60, frozenset(ids))


def ran(day=MON, km=5, sport="running", minutes=30, gid=None):
    return Performed(sport, day, km and km * 1000, minutes * 60, gid)


def result(done, *plans):
    found, method = best(done, list(plans))
    return (found.workout_id if found else None), method


def test_garmins_id_wins_over_a_closer_distance_on_the_same_day():
    assert result(ran(km=5, gid=9), plan(1, km=5), plan(2, km=10, day=FRI, ids={9})) == (2, "garmin_id")


def test_same_day_whatever_the_distance():
    assert result(ran(km=9), plan(km=5)) == (1, "same_day")


def test_two_on_one_day_the_closest_in_size():
    assert result(ran(km=9), plan(1, km=4), plan(2, km=10)) == (2, "same_day")
    assert result(ran(km=None, sport="yoga", minutes=20), plan(1, "yoga", km=None, minutes=60),
                  plan(2, "yoga", km=None, minutes=25)) == (2, "same_day")


def test_same_day_before_another_day():
    assert result(ran(km=5), plan(1, day=TUE, km=5), plan(2, day=MON, km=8)) == (2, "same_day")


@pytest.mark.parametrize("day", [SUN, TUE, WED])
def test_moved_by_up_to_two_days(day):
    assert result(ran(day=day, km=5.5), plan(day=MON, km=5)) == (1, "other_day")


@pytest.mark.parametrize("done, planned", [
    (ran(day=FRI), plan(day=MON)),                       # too far
    (ran(day=SUN), plan(day=SAT.replace(day=19))),       # yesterday, but last week
    (ran(day=TUE, km=10), plan(day=MON, km=5)),          # another day and another size
    (ran(sport="cycling"), plan()),
    (ran(sport="tennis_v2", km=None), plan()),
    (ran(sport=None), plan()),
    (ran(day=TUE, km=None), plan(day=MON, km=5)),        # nothing to compare on another day
])
def test_an_extra_workout(done, planned):
    assert result(done, planned) == (None, "extra")


def test_nothing_planned():
    assert result(ran()) == (None, "extra")
