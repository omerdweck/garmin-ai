"""Phone notifications (Web Push): what is sent, to whom, and what is dropped."""

import base64
import json
from unittest.mock import MagicMock, patch

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from sqlmodel import select

from app.core.config import settings
from app.core.vapid_keys import generate
from app.models.push_subscription import PushSubscription
from app.routers.push import allowed_endpoint
from app.services import delivery, push

ENDPOINT = "https://fcm.googleapis.com/fcm/send/abc"


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def _browser_keys() -> tuple[str, str]:
    """What a real browser hands over: its P-256 public key and a 16-byte auth secret."""
    key = ec.generate_private_key(ec.SECP256R1())
    public = key.public_key().public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
    return _b64(public), _b64(b"0123456789abcdef")


@pytest.fixture
def vapid(monkeypatch):
    public_key, private_key = generate()
    monkeypatch.setattr(settings, "vapid_public_key", public_key)
    monkeypatch.setattr(settings, "vapid_private_key", private_key)
    monkeypatch.setattr(settings, "vapid_subject", "mailto:owner@example.com")
    return public_key


def _subscribe(session, user, endpoint=ENDPOINT):
    p256dh, auth = _browser_keys()
    push.subscribe(session, user.id, endpoint, p256dh, auth, "test-agent")


# --- the message -------------------------------------------------------------

def test_the_body_is_plain_text_and_short():
    text = "<b>סיכום יומי</b>\n\nישנת 7 שעות &amp; 20 דקות.  " + "מילה " * 80
    body = push.plain_text(text)
    assert "<b>" not in body and "&amp;" not in body and "\n\n" not in body
    assert body.startswith("סיכום יומי\nישנת 7 שעות & 20 דקות.")
    assert len(body) <= push.BODY_LIMIT and body.endswith("…")


def test_a_tap_opens_the_same_place_as_the_bell():
    assert push.url_for({"type": "activity", "id": 42}) == "/?activity=42"
    assert push.url_for({"type": "tab", "tab": "health", "focus": "metric-avg_hrv"}) == "/?tab=health&focus=metric-avg_hrv"
    assert push.url_for(None) == "/?open=notifications"


@pytest.mark.parametrize("endpoint, ok", [
    (ENDPOINT, True),
    ("https://web.push.apple.com/QGuQyavXutnMm", True),
    ("https://updates.push.services.mozilla.com/wpush/v2/x", True),
    ("https://wns2-db5p.notify.windows.com/w/?token=x", True),
    ("http://fcm.googleapis.com/fcm/send/abc", False),          # not https
    ("https://fcm.googleapis.com:8443/x", False),               # odd port
    ("https://evil.example/fcm.googleapis.com", False),
    ("https://fcm.googleapis.com.evil.example/x", False),
    ("https://notpush.apple.com.evil.example/x", False),
    ("https://user:pw@fcm.googleapis.com/x", False),
    ("https://169.254.169.254/latest/meta-data", False),         # the classic SSRF target
])
def test_only_real_push_services_are_accepted(endpoint, ok):
    assert allowed_endpoint(endpoint) is ok


# --- sending -----------------------------------------------------------------

def test_off_without_keys(session, make_user):
    user = make_user()
    _subscribe(session, user)
    with patch.object(push, "_send_one") as send:
        assert push.send_to_user(session, user.id, "hi") == 0
    send.assert_not_called()


def test_really_encrypts_and_signs(session, make_user, vapid):
    """The real library end to end, with only the HTTP call replaced."""
    user = make_user()
    _subscribe(session, user)
    with patch("requests.post", return_value=MagicMock(status_code=201)) as post:
        assert push.send_to_user(session, user.id, "<b>שלום</b>", {"type": "activity", "id": 7}) == 1
    url = post.call_args.args[0]
    headers = post.call_args.kwargs["headers"]
    assert url == ENDPOINT
    assert headers["content-encoding"] == "aes128gcm"
    assert headers["authorization"].startswith("vapid t=") and vapid in headers["authorization"]
    assert b"\xd7\xa9" not in post.call_args.kwargs["data"]  # encrypted: the Hebrew isn't readable
    assert session.exec(select(PushSubscription)).one().last_sent_at is not None


def test_every_device_gets_it_and_dead_ones_are_dropped(session, make_user, vapid):
    user, other = make_user(), make_user()
    _subscribe(session, user, ENDPOINT + "1")
    _subscribe(session, user, ENDPOINT + "2")
    _subscribe(session, user, ENDPOINT + "3")
    _subscribe(session, other, ENDPOINT + "4")
    sent = []

    def fake(sub, data):
        sent.append((sub.endpoint, data))
        return {ENDPOINT + "2": 410, ENDPOINT + "3": 500}.get(sub.endpoint)

    with patch.object(push, "_send_one", side_effect=fake):
        assert push.send_to_user(session, user.id, "hello", None, tag="t") == 1

    assert [e for e, _ in sent] == [ENDPOINT + "1", ENDPOINT + "2", ENDPOINT + "3"]  # never the other user's
    assert sent[0][1] == {"title": "Garmin Assistant", "body": "hello", "url": "/?open=notifications", "tag": "t"}
    left = {s.endpoint for s in session.exec(select(PushSubscription)).all()}
    assert left == {ENDPOINT + "1", ENDPOINT + "3", ENDPOINT + "4"}  # 410 gone, a 500 may recover


def test_a_crash_never_escapes(session, make_user, vapid):
    user = make_user()
    _subscribe(session, user)
    with patch.object(push, "_send_one", side_effect=RuntimeError("boom")):
        assert push.send_to_user(session, user.id, "hello") == 0


def test_a_browser_moves_to_whoever_turned_it_on_last(session, make_user):
    first, second = make_user(), make_user()
    _subscribe(session, first)
    _subscribe(session, second)
    [sub] = session.exec(select(PushSubscription)).all()
    assert sub.user_id == second.id


def test_unsubscribe_only_touches_your_own(session, make_user):
    owner, stranger = make_user(), make_user()
    _subscribe(session, owner)
    push.unsubscribe(session, stranger.id, ENDPOINT)
    assert session.exec(select(PushSubscription)).one().user_id == owner.id
    push.unsubscribe(session, owner.id, ENDPOINT)
    assert session.exec(select(PushSubscription)).all() == []


# --- through delivery ----------------------------------------------------------

def test_delivery_pushes_once_even_when_retried(session, make_user, vapid):
    user = make_user()
    _subscribe(session, user)
    with patch("app.services.delivery.send_telegram_message"), \
         patch.object(push, "_send_one", return_value=None) as send:
        for _ in range(2):
            delivery.notify(session, user, "<b>סיכום</b>", kind="daily_summary", source_key="daily_summary:2026-12-15")
    assert send.call_count == 1
    data = send.call_args.args[1]
    assert data["body"] == "סיכום" and data["tag"] == "daily_summary:2026-12-15"


def test_a_website_only_user_gets_the_push(session, make_user, vapid):
    user = make_user(telegram_chat_id=None)
    _subscribe(session, user)
    with patch("app.services.delivery.send_telegram_message") as telegram, \
         patch.object(push, "_send_one", return_value=None) as send:
        delivery.notify(session, user, "hi", kind="reminder", source_key="reminder:1")
    telegram.assert_not_called()
    assert send.call_count == 1


def test_the_generated_keys_have_the_browsers_shape():
    public_key, private_key = generate()
    assert len(base64.urlsafe_b64decode(public_key + "==")) == 65  # 0x04 + X + Y
    assert len(base64.urlsafe_b64decode(private_key + "==")) == 32
    assert json.dumps(public_key).isascii()


def test_the_coachs_message_after_a_workout_is_pushed_and_opens_it(session, make_user, vapid, monkeypatch):
    import app.services.coach_events as ce
    from app.models.coach_event import KIND_POST_WORKOUT

    monkeypatch.setitem(ce.COMPOSERS, KIND_POST_WORKOUT, ce.Composer(lambda s, u, e: "כל הכבוד!", uses_ai=False))
    user = make_user(telegram_chat_id=None)
    _subscribe(session, user)
    event = ce.record_event(session, user.id, KIND_POST_WORKOUT, "post_workout:42", {"activity_id": 42})
    with patch.object(push, "_send_one", return_value=None) as send:
        assert ce.deliver(session, event.id) == "sent"
        assert ce.deliver(session, event.id) == "already_handled"
    assert send.call_count == 1
    assert send.call_args.args[1]["url"] == "/?activity=42"


# --- one buzz, never two ----------------------------------------------------------

def _notify(session, user, status, times=1):
    with patch("app.services.delivery.send_telegram_message") as telegram, \
         patch.object(push, "_send_one", return_value=status) as send:
        for _ in range(times):
            delivery.notify(session, user, "hi", kind="reminder", source_key="reminder:1")
    return telegram.call_count, send.call_count


def test_the_app_alone_when_it_has_notifications_on(session, make_user, vapid):
    user = make_user()
    _subscribe(session, user)
    assert _notify(session, user, None, times=2) == (0, 1)  # a retry stays quiet too


def test_telegram_when_no_device_took_it(session, make_user, vapid):
    user = make_user()
    _subscribe(session, user)
    assert _notify(session, user, 410) == (1, 1)
    # The dead device is forgotten, so from now on it is Telegram as before.
    assert push.has_device(session, user.id) is False


def test_telegram_alone_without_the_app(session, make_user, vapid):
    user, other = make_user(), make_user()
    _subscribe(session, other)  # someone else's phone changes nothing here
    with patch("app.services.delivery.send_telegram_message") as telegram, patch.object(push, "_send_one") as send:
        delivery.notify(session, user, "hi", kind="reminder", source_key="reminder:1")
    assert telegram.call_count == 1 and send.call_count == 0


@pytest.mark.parametrize("subscribed, status, telegram_count, push_count", [
    (True, None, 0, 1), (True, 410, 1, 1), (False, None, 1, 0),
])
def test_the_coachs_messages_follow_the_same_rule(
    session, make_user, vapid, monkeypatch, subscribed, status, telegram_count, push_count,
):
    from app.models.coach_event import KIND_POST_WORKOUT, STATUS_SENT
    from app.services import coach_events as ce

    monkeypatch.setitem(ce.COMPOSERS, KIND_POST_WORKOUT, ce.Composer(lambda *_: "כל הכבוד", uses_ai=False))
    user = make_user()
    if subscribed:
        _subscribe(session, user)
    event = ce.record_event(session, user.id, KIND_POST_WORKOUT, "post_workout:42", {"activity_id": 42})
    with patch.object(ce, "send_telegram_message") as first, \
         patch("app.services.delivery.send_telegram_message") as fallback, \
         patch.object(push, "_send_one", return_value=status) as send:
        assert ce.deliver(session, event.id) == "sent"
    session.refresh(event)
    assert event.status == STATUS_SENT
    assert first.call_count + fallback.call_count == telegram_count and send.call_count == push_count
