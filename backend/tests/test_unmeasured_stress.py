"""
Garmin sends -1 or -2 for a day whose stress it could not measure. That is
not a reading: it must not be stored, averaged, or shown to the coach.
"""

import importlib.util
from datetime import date
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlmodel import select

from app.core.garmin_client import measured_stress
from app.models.daily_metric import DailyMetric
from app.services.garmin_sync import _apply_daily_metric
from app.services.health_day import _summary

DAY = date(2026, 11, 28)
VERSIONS = Path(__file__).parent.parent / "alembic" / "versions"


def _payload(average, highest, asleep):
    return {
        "summary": {"averageStressLevel": average, "maxStressLevel": highest, "restingHeartRate": 48},
        "sleep": {"dailySleepDTO": {"avgSleepStress": asleep}},
        "hrv": {},
        "max_metrics": [],
    }


@pytest.mark.parametrize("sent, kept", [(-1, None), (-2, None), (None, None), ("28", None), (True, None), (0, 0), (28, 28), (17.5, 17.5)])
def test_only_a_real_level_counts(sent, kept):
    assert measured_stress(sent) == kept


def test_sync_stores_an_unmeasured_day_as_empty(session, make_user):
    user = make_user()
    _apply_daily_metric(session, user.id, DAY, _payload(-1, -2, -1))
    session.commit()
    metric = session.exec(select(DailyMetric)).one()
    assert (metric.avg_stress_level, metric.max_stress_level, metric.avg_sleep_stress) == (None, None, None)
    assert metric.resting_heart_rate == 48
    # What Garmin really said is still there.
    assert metric.raw_json["summary"]["averageStressLevel"] == -1


def test_sync_keeps_a_measured_day(session, make_user):
    user = make_user()
    _apply_daily_metric(session, user.id, DAY, _payload(0, 88, 14.5))
    session.commit()
    metric = session.exec(select(DailyMetric)).one()
    assert (metric.avg_stress_level, metric.max_stress_level, metric.avg_sleep_stress) == (0, 88, 14.5)


def test_day_view_shows_no_reading():
    assert _summary({"averageStressLevel": -1})["avg_stress"] is None
    assert _summary({"averageStressLevel": 31})["avg_stress"] == 31


def test_migration_clears_only_the_negative_ones(session, make_user):
    user = make_user()
    session.add(DailyMetric(user_id=user.id, date=date(2026, 11, 1), avg_stress_level=-1, max_stress_level=-2, avg_sleep_stress=-1, steps=100))
    session.add(DailyMetric(user_id=user.id, date=date(2026, 11, 2), avg_stress_level=0, max_stress_level=90, avg_sleep_stress=12))
    session.commit()

    spec = importlib.util.spec_from_file_location("clear_stress", next(VERSIONS.glob("d3f5b7c9e1a4_*.py")))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.op = Operations(MigrationContext.configure(session.connection()))
    module.upgrade()
    session.commit()
    session.expire_all()

    empty, real = session.exec(select(DailyMetric).order_by(DailyMetric.date)).all()
    assert (empty.avg_stress_level, empty.max_stress_level, empty.avg_sleep_stress, empty.steps) == (None, None, None, 100)
    assert (real.avg_stress_level, real.max_stress_level, real.avg_sleep_stress) == (0, 90, 12)
