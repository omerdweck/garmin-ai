"""
One account in both places (services/web_auth.py): a Telegram member adding
a website login, and a website member joining their Telegram - without ever
making a second account.
"""

from datetime import timedelta

from sqlmodel import select

from app.models.user import User
from app.models.web_auth import SIGNUP_APPROVED, SIGNUP_LINKING, AuthToken, WebSession, WebSignup
from app.services import web_auth

PASSWORD = "correct horse battery"


def _link(session, user, email="dana@example.com", password=PASSWORD):
    token = web_auth.issue_link_token(session, user.id)
    return web_auth.start_link(session, token, email, password, "Dana")


def _linked(session, user, email="dana@example.com"):
    outcome = _link(session, user, email)
    return web_auth.verify_email(session, outcome.verify_token)


# --- bot -> website ------------------------------------------------------------

def test_a_telegram_member_gets_a_website_login_on_the_same_account(session, make_user):
    user = make_user()

    signup = _linked(session, user)

    session.refresh(user)
    assert signup.status == SIGNUP_APPROVED and signup.user_id == user.id
    assert user.email == "dana@example.com" and user.hashed_password
    status, user_id = web_auth.log_in(session, "dana@example.com", PASSWORD)
    assert (status, user_id) == (web_auth.LOGIN_OK, user.id)
    assert len(session.exec(select(User)).all()) == 1  # no second account


def test_nothing_changes_on_the_account_until_the_email_is_verified(session, make_user):
    user = make_user()

    outcome = _link(session, user)

    session.refresh(user)
    assert outcome.status == web_auth.LINK_OK
    assert user.email is None and user.hashed_password is None
    assert session.exec(select(WebSignup.status)).one() == SIGNUP_LINKING


def test_the_bots_link_works_once(session, make_user):
    user = make_user()
    token = web_auth.issue_link_token(session, user.id)

    assert web_auth.start_link(session, token, "dana@example.com", PASSWORD, "Dana").status == web_auth.LINK_OK
    again = web_auth.start_link(session, token, "other@example.com", PASSWORD, "Dana")
    assert again.status == web_auth.LINK_BAD_TOKEN


def test_asking_the_bot_again_kills_the_older_link(session, make_user):
    user = make_user()
    old = web_auth.issue_link_token(session, user.id)
    web_auth.issue_link_token(session, user.id)

    assert web_auth.start_link(session, old, "dana@example.com", PASSWORD, "Dana").status == web_auth.LINK_BAD_TOKEN


def test_an_expired_link_is_refused(session, make_user):
    user = make_user()
    token = web_auth.issue_link_token(session, user.id)
    row = session.exec(select(AuthToken)).one()
    row.expires_at = row.expires_at - web_auth.LINK_LIFETIME - timedelta(seconds=1)
    session.add(row)
    session.commit()

    assert web_auth.start_link(session, token, "dana@example.com", PASSWORD, "Dana").status == web_auth.LINK_BAD_TOKEN


def test_a_deactivated_member_cannot_link(session, make_user):
    user = make_user()
    token = web_auth.issue_link_token(session, user.id)
    user.is_active = False
    session.add(user)
    session.commit()

    assert web_auth.start_link(session, token, "dana@example.com", PASSWORD, "Dana").status == web_auth.LINK_BAD_TOKEN


def test_an_address_of_another_account_is_refused(session, make_user):
    make_user(email="dana@example.com", hashed_password="x")
    user = make_user()

    assert _link(session, user).status == web_auth.LINK_EMAIL_TAKEN


def test_an_address_waiting_for_the_owner_is_refused(session, make_user):
    signup = web_auth.register(session, "dana@example.com", PASSWORD, "Dana")
    web_auth.verify_email(session, signup.verify_token)
    user = make_user()

    assert _link(session, user).status == web_auth.LINK_EMAIL_TAKEN


def test_a_strangers_unverified_signup_does_not_block_the_address(session, make_user):
    stranger = web_auth.register(session, "dana@example.com", "stranger password!", "X")
    user = make_user()

    assert _linked(session, user) is not None
    assert web_auth.verify_email(session, stranger.verify_token) is None
    session.refresh(user)
    assert user.email == "dana@example.com"


def test_a_member_who_already_has_a_login_is_told_so(session, make_user):
    user = make_user()
    _linked(session, user)

    assert _link(session, user, email="new@example.com").status == web_auth.LINK_ALREADY


def test_a_second_try_with_another_address_replaces_the_first(session, make_user):
    user = make_user()
    first = _link(session, user, email="typo@example.con")
    second = _link(session, user, email="dana@example.com")

    assert web_auth.verify_email(session, first.verify_token) is None
    assert web_auth.verify_email(session, second.verify_token) is not None
    assert session.exec(select(WebSignup.email)).all() == ["dana@example.com"]


def test_the_address_is_rechecked_when_the_link_is_opened(session, make_user):
    user = make_user()
    outcome = _link(session, user)
    make_user(email="dana@example.com", hashed_password="x")  # taken meanwhile

    assert web_auth.verify_email(session, outcome.verify_token) is None
    session.refresh(user)
    assert user.email is None


def test_that_wasnt_me_removes_the_website_login_and_nothing_else(session, make_user):
    user = make_user()
    _linked(session, user)
    _, user_id = web_auth.log_in(session, "dana@example.com", PASSWORD)
    web_auth.start_session(session, user_id, None)

    assert web_auth.undo_link(session, user.id)

    session.refresh(user)
    assert user.email is None and user.hashed_password is None
    assert user.telegram_chat_id is not None and user.is_active
    assert all(s.revoked_at is not None for s in session.exec(select(WebSession)).all())
    assert session.exec(select(WebSignup)).all() == []
    # The address is free again: the real owner can link it properly.
    assert _link(session, user).status == web_auth.LINK_OK


# --- website -> bot ------------------------------------------------------------

def test_a_website_member_joins_their_telegram(session, make_user):
    user = make_user(telegram_chat_id=None, email="dana@example.com", hashed_password="x")
    code = web_auth.telegram_link_token(session, user.id)

    assert code.startswith(web_auth.WEB_LINK_PREFIX) and len(code) <= 64
    assert web_auth.peek_web_link(session, code).id == user.id
    outcome, joined = web_auth.accept_web_link(session, code, chat_id=555)

    assert outcome == web_auth.WEB_LINK_OK and joined.id == user.id
    session.refresh(user)
    assert user.telegram_chat_id == 555
    assert len(session.exec(select(User)).all()) == 1


def test_peeking_does_not_use_the_code_up(session, make_user):
    user = make_user(telegram_chat_id=None)
    code = web_auth.telegram_link_token(session, user.id)

    web_auth.peek_web_link(session, code)
    web_auth.peek_web_link(session, code)

    assert web_auth.accept_web_link(session, code, chat_id=555)[0] == web_auth.WEB_LINK_OK


def test_the_code_works_once(session, make_user):
    user = make_user(telegram_chat_id=None)
    code = web_auth.telegram_link_token(session, user.id)
    web_auth.accept_web_link(session, code, chat_id=555)

    assert web_auth.peek_web_link(session, code) is None
    assert web_auth.accept_web_link(session, code, chat_id=556)[0] == web_auth.WEB_LINK_BAD_TOKEN


def test_a_telegram_that_already_has_an_account_is_not_moved(session, make_user):
    make_user(telegram_chat_id=555)
    web_user = make_user(telegram_chat_id=None)
    code = web_auth.telegram_link_token(session, web_user.id)

    outcome, _ = web_auth.accept_web_link(session, code, chat_id=555)

    assert outcome == web_auth.WEB_LINK_CHAT_TAKEN
    session.refresh(web_user)
    assert web_user.telegram_chat_id is None


def test_opening_your_own_code_from_your_own_telegram_is_fine(session, make_user):
    user = make_user(telegram_chat_id=555)
    code = web_auth.telegram_link_token(session, user.id)

    assert web_auth.accept_web_link(session, code, chat_id=555)[0] == web_auth.WEB_LINK_ALREADY


def test_codes_from_the_bots_link_are_not_accepted_here(session, make_user):
    user = make_user(telegram_chat_id=None)
    raw = web_auth.issue_link_token(session, user.id)

    assert web_auth.peek_web_link(session, web_auth.WEB_LINK_PREFIX + raw) is None
    assert web_auth.peek_web_link(session, "plain-start-parameter") is None
