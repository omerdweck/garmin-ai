"""
The website login rules (app/services/web_auth.py), without HTTP.
"""

from datetime import timedelta

import pytest
from sqlmodel import select

from app.core import security
from app.models.user import User
from app.models.web_auth import (
    SIGNUP_APPROVED,
    SIGNUP_PENDING,
    SIGNUP_REJECTED,
    AuthToken,
    WebSession,
    WebSignup,
    naive_now,
)
from app.services import web_auth

PASSWORD = "correct horse battery"


def _signup(session, email="dana@example.com", password=PASSWORD):
    return web_auth.register(session, email, password, "Dana")


def _approved(session, email="dana@example.com", password=PASSWORD):
    token = _signup(session, email, password).verify_token
    signup = web_auth.verify_email(session, token)
    return web_auth.decide_signup(session, signup.id, approved=True).user


# --- signup and verification ---------------------------------------------------

def test_register_stores_a_hash_never_the_link_or_password(session):
    outcome = _signup(session)

    signup = session.exec(select(WebSignup)).one()
    token = session.exec(select(AuthToken)).one()
    assert outcome.verify_token and not outcome.already_known
    assert PASSWORD not in signup.password_hash
    assert token.token_hash == security.hash_secret_token(outcome.verify_token)
    assert outcome.verify_token not in token.token_hash


def test_email_is_normalized(session):
    _signup(session, email="  Dana@Example.COM ")
    assert session.exec(select(WebSignup.email)).one() == "dana@example.com"


def test_registering_again_before_verifying_kills_the_first_link(session):
    first = _signup(session).verify_token
    second = _signup(session, password="another long password").verify_token

    assert web_auth.verify_email(session, first) is None
    assert web_auth.verify_email(session, second) is not None
    assert len(session.exec(select(WebSignup)).all()) == 1


def test_a_known_address_is_not_registered_again(session, make_user):
    make_user(email="taken@example.com")
    outcome = _signup(session, email="taken@example.com")
    assert outcome.already_known and outcome.verify_token is None
    assert session.exec(select(WebSignup)).all() == []


def test_a_pending_address_cannot_be_overwritten(session):
    web_auth.verify_email(session, _signup(session).verify_token)

    outcome = _signup(session, password="attacker password!")

    assert outcome.already_known
    status, _ = web_auth.log_in(session, "dana@example.com", PASSWORD)
    assert status == web_auth.LOGIN_PENDING


def test_verification_link_works_once(session):
    token = _signup(session).verify_token
    assert web_auth.verify_email(session, token).status == SIGNUP_PENDING
    assert web_auth.verify_email(session, token) is None


def test_expired_verification_link_is_refused(session):
    token = _signup(session).verify_token
    row = session.exec(select(AuthToken)).one()
    row.expires_at = naive_now() - timedelta(seconds=1)
    session.add(row)
    session.commit()
    assert web_auth.verify_email(session, token) is None


def test_garbage_link_is_refused(session):
    assert web_auth.verify_email(session, "not-a-token") is None


# --- the owner's decision ------------------------------------------------------

def test_approval_creates_the_user_with_the_signup_password(session):
    user = _approved(session)

    assert user.email == "dana@example.com" and user.is_active and user.telegram_chat_id is None
    assert user.terms_accepted_at is not None
    assert session.exec(select(WebSignup)).one().status == SIGNUP_APPROVED
    assert web_auth.log_in(session, "dana@example.com", PASSWORD) == (web_auth.LOGIN_OK, user.id)


def test_rejection_creates_nobody(session):
    signup = web_auth.verify_email(session, _signup(session).verify_token)
    decision = web_auth.decide_signup(session, signup.id, approved=False)

    assert decision.signup.status == SIGNUP_REJECTED and decision.user is None
    assert session.exec(select(User)).all() == []
    assert web_auth.log_in(session, "dana@example.com", PASSWORD)[0] == web_auth.LOGIN_FAILED


def test_an_unverified_signup_cannot_be_approved(session):
    _signup(session)
    signup = session.exec(select(WebSignup)).one()
    assert web_auth.decide_signup(session, signup.id, approved=True) is None


def test_a_decision_is_made_once(session):
    signup = web_auth.verify_email(session, _signup(session).verify_token)
    web_auth.decide_signup(session, signup.id, approved=True)
    assert web_auth.decide_signup(session, signup.id, approved=False) is None


def test_max_users_applies_to_the_website_too(session, make_user, monkeypatch):
    monkeypatch.setattr(web_auth.settings, "max_users", 1)
    make_user()
    signup = web_auth.verify_email(session, _signup(session).verify_token)

    decision = web_auth.decide_signup(session, signup.id, approved=True)

    assert decision.full and decision.user is None
    assert session.get(WebSignup, signup.id).status == SIGNUP_PENDING  # can be approved once there's room


# --- login ---------------------------------------------------------------------

def test_wrong_password_and_unknown_email_look_the_same(session):
    _approved(session)
    assert web_auth.log_in(session, "dana@example.com", "wrong password!!") == (web_auth.LOGIN_FAILED, None)
    assert web_auth.log_in(session, "nobody@example.com", PASSWORD) == (web_auth.LOGIN_FAILED, None)


def test_pending_is_only_told_with_the_right_password(session):
    _signup(session)
    assert web_auth.log_in(session, "dana@example.com", PASSWORD)[0] == web_auth.LOGIN_PENDING
    assert web_auth.log_in(session, "dana@example.com", "wrong password!!")[0] == web_auth.LOGIN_FAILED


def test_a_telegram_only_user_has_no_password_to_log_in_with(session, make_user):
    make_user(email="bot@example.com")  # no hashed_password
    assert web_auth.log_in(session, "bot@example.com", "")[0] == web_auth.LOGIN_FAILED


def test_a_deactivated_user_cannot_log_in(session):
    user = _approved(session)
    user.is_active = False
    session.add(user)
    session.commit()
    assert web_auth.log_in(session, "dana@example.com", PASSWORD)[0] == web_auth.LOGIN_FAILED


# --- sessions ------------------------------------------------------------------

def test_refresh_rotates_the_token(session):
    user = _approved(session)
    web_session, first = web_auth.start_session(session, user.id, "Firefox")

    rotated, second = web_auth.refresh(session, first)

    assert rotated.id == web_session.id and second != first
    assert web_auth.refresh(session, second) is not None


def test_replaying_a_used_refresh_token_ends_the_session(session):
    user = _approved(session)
    web_session, first = web_auth.start_session(session, user.id, None)
    _, second = web_auth.refresh(session, first)

    assert web_auth.refresh(session, first) is None  # the thief's copy
    assert web_auth.refresh(session, second) is None  # and now the real one too
    assert not web_auth.session_is_live(session, web_session.id, user.id)


def test_logout_ends_only_that_session(session):
    user = _approved(session)
    a, raw_a = web_auth.start_session(session, user.id, None)
    b, _ = web_auth.start_session(session, user.id, None)

    web_auth.end_session(session, raw_a)

    assert not web_auth.session_is_live(session, a.id, user.id)
    assert web_auth.session_is_live(session, b.id, user.id)


def test_an_expired_session_cannot_be_refreshed(session):
    user = _approved(session)
    web_session, raw = web_auth.start_session(session, user.id, None)
    web_session.expires_at = naive_now() - timedelta(seconds=1)
    session.add(web_session)
    session.commit()
    assert web_auth.refresh(session, raw) is None


def test_a_session_belongs_to_its_user(session):
    user = _approved(session)
    other = _approved(session, email="other@example.com")
    web_session, _ = web_auth.start_session(session, user.id, None)
    assert not web_auth.session_is_live(session, web_session.id, other.id)


def test_only_the_hash_of_the_refresh_token_is_stored(session):
    user = _approved(session)
    _, raw = web_auth.start_session(session, user.id, None)
    row = session.exec(select(WebSession)).one()
    assert row.refresh_hash == security.hash_secret_token(raw) and raw not in row.refresh_hash


# --- password reset ------------------------------------------------------------

def test_reset_sets_the_password_and_ends_every_session(session):
    user = _approved(session)
    web_session, raw_refresh = web_auth.start_session(session, user.id, None)

    token = web_auth.request_reset(session, "dana@example.com")
    assert web_auth.reset_password(session, token, "a brand new password") is not None

    assert web_auth.log_in(session, "dana@example.com", "a brand new password")[0] == web_auth.LOGIN_OK
    assert web_auth.log_in(session, "dana@example.com", PASSWORD)[0] == web_auth.LOGIN_FAILED
    assert web_auth.refresh(session, raw_refresh) is None


def test_reset_link_works_once(session):
    _approved(session)
    token = web_auth.request_reset(session, "dana@example.com")
    assert web_auth.reset_password(session, token, "first new password") is not None
    assert web_auth.reset_password(session, token, "second new password") is None


def test_only_the_newest_reset_link_works(session):
    _approved(session)
    old = web_auth.request_reset(session, "dana@example.com")
    new = web_auth.request_reset(session, "dana@example.com")
    assert web_auth.reset_password(session, old, "some new password") is None
    assert web_auth.reset_password(session, new, "some new password") is not None


def test_no_reset_link_for_an_unknown_address(session):
    assert web_auth.request_reset(session, "nobody@example.com") is None


def test_a_verification_link_cannot_reset_a_password(session):
    _approved(session)
    other_token = _signup(session, email="x@example.com").verify_token
    assert web_auth.reset_password(session, other_token, "some new password") is None


# --- passwords -----------------------------------------------------------------

@pytest.mark.parametrize(
    "password, ok",
    [
        ("short", False),
        ("ten chars!", True),
        ("a" * 72, True),
        ("a" * 73, False),
        ("א" * 36, True),  # two bytes each: exactly 72
        ("א" * 37, False),
    ],
)
def test_password_rules(password, ok):
    assert (security.password_problem(password) is None) is ok


def test_web_tokens_are_not_miniapp_tokens():
    web = security.create_web_token(1, 7)
    assert security.decode_web_token(web) == (1, 7)
    assert security.decode_miniapp_token(web) is None
    assert security.decode_web_token(security.create_miniapp_token(1)) is None
    assert security.decode_web_token(security.create_access_token(1)) is None
