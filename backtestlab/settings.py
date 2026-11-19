"""Runtime settings from the environment / ``.env``. Secrets are ``SecretStr`` so they never
appear in reprs, logs or tracebacks. Lives outside ``core`` because it is infrastructure."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class MissingCredentialsError(RuntimeError):
    pass


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", env_file_encoding="utf-8", extra="ignore", frozen=True
    )

    kite_api_key: SecretStr | None = None
    kite_api_secret: SecretStr | None = None
    kite_access_token: SecretStr | None = None

    data_dir: Path = Path("./data_store")
    database_url: str = "sqlite:///./data_store/backtestlab.db"
    log_level: str = "INFO"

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
