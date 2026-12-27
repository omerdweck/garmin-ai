"""A refused form says which field is wrong, and never repeats what was typed."""

import pytest
from fastapi.testclient import TestClient

from app.webapp import app

HEADERS = {"X-Requested-With": "garmin-ai"}


@pytest.fixture
def client():
    return TestClient(app, raise_server_exceptions=False)


def test_a_refused_password_is_not_sent_back(client):
    password = "my-secret-" * 30  # past the form's limit
    answer = client.post(
        "/api/web/auth/login", json={"email": "someone@example.com", "password": password}, headers=HEADERS
    )
    assert answer.status_code == 422
    assert "my-secret" not in answer.text
    assert answer.json()["detail"][0]["loc"] == ["body", "password"]


def test_a_missing_field_does_not_send_the_others_back(client):
    answer = client.post("/api/web/auth/login", json={"password": "my-secret-password"}, headers=HEADERS)
    assert answer.status_code == 422
    assert "my-secret" not in answer.text
