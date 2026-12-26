# ruff: noqa: F811 - the web API fixtures are imported by name, then requested as arguments
"""
Text that JSON allows and Postgres or bcrypt does not: a NUL character, and
half of a surrogate pair. An unhandled one is a 500 and a line in the error
log each time, on forms open to anyone. Refused by app/core/clean_input.py.
"""

import pytest
from fastapi.testclient import TestClient
from sqlmodel import select

from app.models.web_auth import WebSignup
from app.webapp import app
from tests.test_web_auth_api import CSRF, admin_db, client, migrated, outbox  # noqa: F401

HALF = "\\ud800"
JSON = {**CSRF, "Content-Type": "application/json"}


def _signup(name="Dana", password="correct horse battery"):
    return f'{{"email":"d@example.com","password":"{password}","display_name":"{name}","accept_terms":true}}'


@pytest.mark.parametrize(
    "path, body, expected",
    [
        ("/api/web/auth/login", f'{{"email":"d@example.com","password":"{HALF}aaaaaaaaaaa"}}', 422),
        ("/api/web/auth/register", _signup(password=f"{HALF}aaaaaaaaaaa"), 422),
        ("/api/web/auth/register", _signup(name=f"D{HALF}"), 422),
        ("/api/web/auth/register", _signup(name="D\\u0000a\\u0007na"), 422),
        ("/api/web/auth/register", _signup(name="  \\u0000 "), 422),
        ("/api/web/auth/verify", f'{{"token":"{HALF}"}}', 422),
        ("/api/web/auth/password/reset", f'{{"token":"{HALF}","password":"correct horse battery"}}', 422),
        ("/api/web/auth/passkeys/login/finish", f'{{"flow":"{HALF}","credential":{{}}}}', 422),
        ("/api/web/auth/passkeys/login/finish", f'{{"flow":"x","credential":{{"rawId":"{HALF}"}}}}', 422),
        ("/api/auth", f'{{"init_data":"hash={HALF}&a=1"}}', 422),
        ("/api/auth", f'{{"init_data":"hash=1&a={HALF}"}}', 422),
    ],
)
def test_odd_text_is_answered_not_a_crash(client, path, body, expected):
    strict = TestClient(app, raise_server_exceptions=False)
    assert strict.post(path, content=body, headers=JSON).status_code == expected


def test_a_name_is_kept_without_the_control_characters(client, admin_db):
    client.post("/api/web/auth/register", content=_signup(name=" ד\\u0001נ\\u0007ה 👩‍🚀 "), headers=JSON)
    assert admin_db.exec(select(WebSignup.display_name)).one() == "דנה 👩‍🚀"
