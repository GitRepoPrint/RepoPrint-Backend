import pytest
from pydantic import SecretStr

from app.config import Settings


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for name in ("MONGO_URL", "MONGO_DB", "HISTORY_MASTER_KEYS", "HISTORY_ACTIVE_KEY_ID"):
        monkeypatch.delenv(name, raising=False)


def fresh(**values) -> Settings:
    return Settings(_env_file=None, **values)


def test_history_is_off_until_a_mongo_url_and_keys_are_configured():
    settings= fresh()

    assert settings.mongo_url is None
    assert settings.history_master_keys is None
    assert settings.history_active_key_id is None
    assert settings.history_configured is False


def test_history_has_conservative_default_limits():
    settings= fresh()

    assert settings.mongo_db== "repoprint"
    assert settings.history_retention_days== 365
    assert settings.history_max_per_repo== 50
    assert settings.history_min_interval_minutes== 60
    assert settings.history_max_payload_bytes== 12 * 1024 * 1024
    assert settings.history_rate_limit== 10
    assert settings.history_rate_window_seconds== 60


def test_history_is_configured_only_with_all_three_pieces():
    complete= {"mongo_url": SecretStr("mongodb://x"), "history_master_keys": SecretStr("k1:abc"), "history_active_key_id": "k1"}

    assert fresh(**complete).history_configured is True
    for missing in complete:
        assert fresh(**{k: v for k, v in complete.items() if k != missing}).history_configured is False


def test_the_secrets_never_show_up_in_the_settings_representation():
    settings= fresh(mongo_url=SecretStr("mongodb://user:hunter2@host"), history_master_keys=SecretStr("k1:topsecret"))

    assert "hunter2" not in repr(settings)
    assert "topsecret" not in repr(settings)
