"""Runtime settings from the environment / ``.env``. Secrets are ``SecretStr`` so they never
appear in reprs, logs or tracebacks. Lives outside ``core`` because it is infrastructure."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class MissingCredentialsError(RuntimeError):
    pass


class CostDefaults(BaseModel):
    """Defaults a backtest uses when its config does not name its own models / params.

    Override with ``COSTS__<FIELD>``, e.g. ``COSTS__SLIPPAGE_BPS=3``.
    """

    model_config = {"frozen": True}

    cost_model: str = "zerodha"
    slippage_model: str = "fixed_bps"
    slippage_bps: float = Field(default=5.0, ge=0)
    brokerage_per_order: float = Field(default=20.0, ge=0)
    """Flat brokerage cap per executed order, in rupees (Zerodha intraday/F&O)."""
    brokerage_pct: float = Field(default=0.03, ge=0)
    """Percentage brokerage before the cap applies."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_nested_delimiter="__",
        extra="ignore",
        frozen=True,
    )

    kite_api_key: SecretStr | None = None
    kite_api_secret: SecretStr | None = None
    kite_access_token: SecretStr | None = None

    data_dir: Path = Path("./data_store")
    database_url: str = "sqlite:///./data_store/backtestlab.db"
    plugins_dir: Path | None = None
    """Extra directory of plugin files, loaded alongside the built-in ones."""
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    log_format: Literal["console", "json"] = "console"
    costs: CostDefaults = Field(default_factory=CostDefaults)

    def kite_credentials(self) -> tuple[str, str, str]:
        """Return (api_key, api_secret, access_token). Errors name the missing variables only."""
        values = {
            "KITE_API_KEY": self.kite_api_key,
            "KITE_API_SECRET": self.kite_api_secret,
            "KITE_ACCESS_TOKEN": self.kite_access_token,
        }
        missing = [k for k, v in values.items() if v is None or not v.get_secret_value()]
        if missing:
            raise MissingCredentialsError(
                f"Set {', '.join(missing)} in .env or the environment (see .env.example)"
            )
        key, secret, token = (v.get_secret_value() for v in values.values() if v is not None)
        return key, secret, token

    @property
    def candles_dir(self) -> Path:
        return self.data_dir / "candles"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
