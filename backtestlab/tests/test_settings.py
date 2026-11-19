import pytest
from pydantic import ValidationError

from backtestlab.settings import MissingCredentialsError, Settings


def test_secrets_hidden(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("KITE_API_KEY", "key-123")
    monkeypatch.setenv("KITE_API_SECRET", "secret-456")
    monkeypatch.setenv("KITE_ACCESS_TOKEN", "token-789")
    s = Settings(_env_file=None)
    text = repr(s) + str(s) + s.model_dump_json()
    for secret in ("key-123", "secret-456", "token-789"):
        assert secret not in text
    assert s.kite_credentials() == ("key-123", "secret-456", "token-789")


def test_missing_credentials_names_vars_only(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("KITE_API_KEY", "KITE_API_SECRET", "KITE_ACCESS_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("KITE_API_KEY", "key-123")
    s = Settings(_env_file=None)
    with pytest.raises(MissingCredentialsError) as exc:
        s.kite_credentials()
    msg = str(exc.value)
    assert "KITE_API_SECRET" in msg
    assert "KITE_ACCESS_TOKEN" in msg
    assert "key-123" not in msg


def test_defaults_and_nested_costs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COSTS__SLIPPAGE_BPS", "2.5")
    monkeypatch.setenv("LOG_FORMAT", "json")
    monkeypatch.setenv("PLUGINS_DIR", "/tmp/plugins")
    s = Settings(_env_file=None)
    assert s.costs.slippage_bps == 2.5
    assert s.costs.cost_model == "zerodha"
    assert s.log_format == "json"
    assert str(s.plugins_dir) == "/tmp/plugins"


def test_invalid_log_level_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LOG_LEVEL", "LOUD")
    with pytest.raises(ValidationError):
        Settings(_env_file=None)
