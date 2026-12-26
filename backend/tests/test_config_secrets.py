"""Production refuses to start on a placeholder or weak secret, and never prints one."""

import pytest
from pydantic import ValidationError

from app.core import redis_client
from app.core.config import Settings, settings

GOOD = {
    "app_env": "production", "secret_key": "k" * 64, "fernet_key": "f" * 44, "telegram_bot_token": "1:token",
    "postgres_password": "p" * 48, "redis_password": "r" * 64,
}


def _settings(**changes) -> Settings:
    return Settings(_env_file=None, **{**GOOD, **changes})


def test_real_secrets_start():
    _settings()


def test_the_website_process_starts_with_the_keys_it_is_denied_left_blank():
    _settings(fernet_key="", anthropic_api_key="", garmin_handoff_private_key="")


@pytest.mark.parametrize("name, value", [
    ("secret_key", "change_me_generate_a_real_random_secret"),
    ("fernet_key", "change_me_generate_a_real_fernet_key"),
    ("telegram_bot_token", "change_me_your_botfather_token"),
    ("postgres_password", "change_me_generate_a_real_random_password"),
    ("secret_key", "short-but-secret"),
    ("redis_password", ""),
])
def test_a_placeholder_or_weak_secret_is_refused_by_name(name, value):
    with pytest.raises(ValidationError) as error:
        _settings(**{name: value})
    message = str(error.value)
    assert name.upper() in message
    for secret in {**GOOD, name: value}.values():
        assert secret in ("", "production") or secret not in message


def test_development_still_starts_from_the_example_file():
    _settings(app_env="development", secret_key="change_me_generate_a_real_random_secret", redis_password="")


def test_the_redis_password_reaches_celery_and_every_other_client(monkeypatch):
    assert _settings(redis_password="a/b@c:d").redis_url .startswith("redis://:a%2Fb%40c%3Ad@")
    monkeypatch.setattr(settings, "redis_password", "secret")
    assert redis_client.connect().connection_pool.connection_kwargs["password"] == "secret"
    monkeypatch.setattr(settings, "redis_password", "")
    assert redis_client.connect().connection_pool.connection_kwargs["password"] is None


def test_no_module_opens_its_own_redis_connection():
    from pathlib import Path

    app_dir = Path(redis_client.__file__).parents[1]
    found = [str(p.relative_to(app_dir)) for p in app_dir.rglob("*.py")
             if "redis.Redis(" in p.read_text() or "Redis.from_url(" in p.read_text()]
    assert found == ["core/redis_client.py"]
