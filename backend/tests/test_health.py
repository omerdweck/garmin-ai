"""The app's health check: what counts as a problem, and when the owner is told."""
from datetime import datetime, timedelta, timezone

from sqlmodel import select

from app.models.garmin_account import GarminAccount
from app.models.user import User
from app.services import health

NOW = 1_800_000_000.0
NOW_DT = datetime.fromtimestamp(NOW, timezone.utc)


class FakeRedis:
    def __init__(self):
        self.kv, self.hashes, self.lists = {}, {}, {}

    def set(self, key, value, ex=None):
        self.kv[key] = value

    def llen(self, key):
        return self.lists.get(key, 0)

    def hgetall(self, key):
        return {k.encode(): v.encode() for k, v in self.hashes.get(key, {}).items()}

    def hset(self, key, field, value):
        self.hashes.setdefault(key, {})[field] = value

    def hdel(self, key, field):
        self.hashes.get(key, {}).pop(field, None)


def _account(session, chat_id, synced_hours_ago, active=True, paused=False):
    user = User(telegram_chat_id=chat_id, is_active=active)
    session.add(user)
    session.commit()
    stamp = (NOW_DT - timedelta(hours=synced_hours_ago)).replace(tzinfo=None)
    session.add(GarminAccount(
        user_id=user.id, encrypted_token="x", linked_at=stamp - timedelta(days=30), last_sync_at=stamp,
        disconnected_at=stamp if paused else None, last_sync_error="429 Too Many Requests" if synced_hours_ago > 30 else None,
    ))
    session.commit()
    return user.id


def test_only_active_unpaused_accounts_past_the_limit_count(session):
    _account(session, 1, synced_hours_ago=5)
    stale = _account(session, 2, synced_hours_ago=40)
    _account(session, 3, synced_hours_ago=40, paused=True)
    _account(session, 4, synced_hours_ago=40, active=False)

    [problem] = health.stale_syncs(session, NOW_DT)
    assert f"#{stale}" in problem.text and "1 מתוך 2" in problem.text and "429" in problem.text


def test_a_fresh_link_without_a_sync_yet_is_not_stale(session):
    user = User(telegram_chat_id=9, is_active=True)
    session.add(user)
    session.commit()
    session.add(GarminAccount(user_id=user.id, encrypted_token="x", linked_at=(NOW_DT - timedelta(hours=1)).replace(tzinfo=None)))
    session.commit()
    assert health.stale_syncs(session, NOW_DT) == []


def test_a_backed_up_queue_is_a_problem():
    redis = FakeRedis()
    redis.lists = {"celery": 5, "coach": 50}
    assert [p.key for p in health.backed_up_queues(redis)] == ["queue:coach"]


def test_alert_once_repeat_after_a_while_then_resolve(session):
    _account(session, 1, synced_hours_ago=40)
    redis, sent = FakeRedis(), []

    health.run(session, redis, sent.append, now_epoch=NOW)
    health.run(session, redis, sent.append, now_epoch=NOW + 900)  # 15 minutes later: quiet
    assert len(sent) == 1 and sent[0].startswith("⚠️")
    assert redis.kv[health.HEARTBEAT_KEY] == int(NOW + 900)

    health.run(session, redis, sent.append, now_epoch=NOW + health.REPEAT_HOURS * 3600)
    assert len(sent) == 2 and sent[1].startswith("🔁")

    account = session.exec(select(GarminAccount)).one()
    account.last_sync_at = NOW_DT.replace(tzinfo=None) + timedelta(hours=13)
    session.add(account)
    session.commit()
    health.run(session, redis, sent.append, now_epoch=NOW + 13 * 3600)
    assert sent[2].startswith("✅ נפתר: סנכרון Garmin")
    assert redis.hashes[health.STATE_KEY] == {}


def test_a_failed_send_is_retried_next_time(session):
    _account(session, 1, synced_hours_ago=40)
    redis = FakeRedis()

    def broken(_text):
        raise RuntimeError("telegram down")

    assert health.run(session, redis, broken, now_epoch=NOW) == []
    assert len(health.run(session, redis, lambda _t: None, now_epoch=NOW + 900)) == 1
