"""Runtime settings from the environment / ``.env``. Secrets are ``SecretStr`` so they never
appear in reprs, logs or tracebacks. Lives outside ``core`` because it is infrastructure."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict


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


class ScheduleSettings(BaseModel):
    """Daily maintenance jobs run by ``backtestlab schedule serve`` (all times are IST, and
    only on NSE trading days). Override with ``SCHEDULE__<FIELD>``, e.g.
    ``SCHEDULE__OPTIONS_UNDERLYINGS=NIFTY,BANKNIFTY``."""

    model_config = {"frozen": True}

    instruments_time: str = Field(default="16:00", pattern=r"^\d{2}:\d{2}$")
    """Sync the NSE / BSE / NFO / BFO instrument master (after the close, so the next day's
    contracts and lot-size changes are in)."""
    update_time: str = Field(default="16:05", pattern=r"^\d{2}:\d{2}$")
    """Incremental candle update of every Kite series already stored."""
    options_time: str = Field(default="16:20", pattern=r"^\d{2}:\d{2}$")
    """Capture today's candles for the live option chain of ``options_underlyings``."""
    options_underlyings: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["NIFTY", "BANKNIFTY"]
    )
    options_expiries: int = Field(default=2, ge=1, le=12)
    options_interval: str = "minute"
    trend_alerts: bool = False
    """Run the ETF Trend Plan alerts: scan your selected ETFs for today's signal and message
    the result on Telegram (``LIVE__TELEGRAM_BOT_TOKEN`` / ``LIVE__TELEGRAM_CHAT_ID``, login
    link from ``LIVE__PUBLIC_URL``). Read-only: no orders."""
    trend_scan_from: str = Field(default="15:00", pattern=r"^\d{2}:\d{2}$")
    trend_scan_until: str = Field(default="15:10", pattern=r"^\d{2}:\d{2}$")
    trend_scan_minutes: int = Field(default=5, ge=1, le=240)
    """Scans run this often between ``from`` and ``until`` (default 15:00 to 15:10, every 5
    minutes, the window before the close in which you decide); each one only messages ETFs that
    newly triggered. A scan skipped for lack of a login is retried."""
    trend_final_time: str = Field(default="15:15", pattern=r"^\d{2}:\d{2}$")
    """The summary scan: the full list is sent even when nothing fired. Before 15:30 it is
    labelled provisional (the close can still change it); from 15:30 on, confirmed."""
    trend_open_browser: bool = True
    """At a login reminder, also open Zerodha's login page in the browser of the machine the
    scheduler runs on. Only when ``LIVE__PUBLIC_URL`` is a local address (localhost): a link
    meant for your phone cannot be opened by the Mac."""
    trend_rsi_min: float = Field(default=50.0, ge=0, le=100)
    trend_nifty_sma: int = Field(default=50, ge=2, le=400)
    retries: int = Field(default=4, ge=0, le=48)
    """Extra attempts per job per day (e.g. when no Kite session is cached yet)."""
    retry_minutes: int = Field(default=15, ge=1, le=720)

    @field_validator("options_underlyings", mode="before")
    @classmethod
    def _split(cls, value: object) -> object:
        if isinstance(value, str):
            text = value.strip()
            if text.startswith("["):
                return json.loads(text)
            return [v.strip().upper() for v in text.split(",") if v.strip()]
        return value


def _csv_list(value: object) -> object:
    """``A,B`` or a JSON list from the environment -> list of upper-case strings."""
    if isinstance(value, str):
        text = value.strip()
        if text.startswith("["):
            return json.loads(text)
        return [v.strip().upper() for v in text.split(",") if v.strip()]
    return value


class LiveSettings(BaseModel):
    """Live / paper trading of a rule strategy's buy signals (``backtestlab live ...``).

    Off by default. Real orders need ``LIVE__ENABLED=true``, ``LIVE__MODE=live`` **and** the
    account armed via ``backtestlab live arm`` / ``POST /live/arm``. Override with
    ``LIVE__<FIELD>``, e.g. ``LIVE__WATCHLIST=NIFTYBEES,GOLDBEES``."""

    model_config = {"frozen": True}

    enabled: bool = False
    """Schedule the live jobs (login reminders, the daily signal check, reconciliation)."""
    mode: Literal["paper", "live"] = "paper"
    """``paper``: simulated orders against live Kite quotes. ``live``: real Kite orders."""
    strategy: str = "etf_ema_rsi_5pct"
    """A rule (YAML) strategy on daily bars; only its ``entry_long`` rule is used."""
    exchange: str = "NSE"
    watchlist: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["NIFTYBEES", "BANKBEES", "GOLDBEES"]
    )
    """Default instruments to watch (``PUT /live/watchlist`` overrides it at runtime)."""
    target_pct: float = Field(default=5.0, gt=0, le=50)
    """GTT sell placed at ``average buy price x (1 + target_pct/100)``. There is no stop."""
    eval_time: str = Field(default="15:00", pattern=r"^\d{2}:\d{2}$")
    """IST time of the daily signal check on the still-forming daily candle."""
    login_reminder_times: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["08:45", "14:30"]
    )
    """IST times at which a Kite login link is sent when no valid session is cached."""
    reconcile_minutes: int = Field(default=2, ge=1, le=60)
    """How often order fills and GTT triggers are synced during market hours."""
    max_alloc_pct: float = Field(default=50.0, gt=0, le=100)
    """Each buy uses at most this % of the available cash left in the cycle."""
    max_order_value: float = Field(default=100_000.0, gt=0)
    """Hard rupee cap per order, whatever the cash balance."""
    max_daily_value: float = Field(default=200_000.0, gt=0)
    """Hard rupee cap on all buys of one day."""
    max_orders_per_day: int = Field(default=3, ge=1, le=50)
    order_type: Literal["LIMIT", "MARKET"] = "LIMIT"
    limit_buffer_bps: float = Field(default=10.0, ge=0, le=200)
    """LIMIT buys are priced at LTP x (1 + buffer) so they fill like a market order but never
    far above the quote."""
    paper_cash: float = Field(default=100_000.0, gt=0)
    """Starting cash of the paper account."""
    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: str | None = None
    public_url: str = "http://127.0.0.1:8000"
    """Base URL of the API as reachable from your phone; login reminders link to
    ``{public_url}/kite/login``."""

    @field_validator("watchlist", "login_reminder_times", mode="before")
    @classmethod
    def _split(cls, value: object) -> object:
        return _csv_list(value)

    @field_validator("login_reminder_times")
    @classmethod
    def _times(cls, value: list[str]) -> list[str]:
        for t in value:
            h, _, m = t.partition(":")
            if not (h.isdigit() and m.isdigit() and int(h) < 24 and int(m) < 60):
                raise ValueError(f"not an HH:MM time: {t!r}")
        return value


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
    """Optional override. Normally ``backtestlab kite login`` caches the daily token instead."""
    kite_callback_host: str = "127.0.0.1"
    kite_callback_port: int = Field(default=5000, ge=1, le=65535)
    """Local port for the login callback; set the app's redirect URL in the Kite developer
    console to ``http://127.0.0.1:5000/kite/callback``."""
    kite_hist_rate: float = Field(default=3.0, gt=0)
    """Max historical-data requests per second."""
    kite_max_retries: int = Field(default=5, ge=0)

    data_dir: Path = Path("./data_store")
    database_url: str = "sqlite:///./data_store/backtestlab.db"
    results_database_url: str | None = None
    """SQLAlchemy URL of the results database (runs, trades, metrics, equity curves).
    Default: ``sqlite:///DATA_DIR/results.db``. Its schema is managed by Alembic."""
    plugins_dir: Path | None = None
    """Extra directory of plugin files, loaded alongside the built-in ones."""

    @field_validator("plugins_dir", mode="before")
    @classmethod
    def _blank_plugins_dir(cls, value: object) -> object:
        """``PLUGINS_DIR=`` (empty, as in .env.example) means unset, not the current folder."""
        return None if isinstance(value, str) and not value.strip() else value

    api_workers: int = Field(default=2, ge=1, le=32)
    """Background job processes the API runs backtests / fetches / scans in."""
    api_job_mode: Literal["process", "thread"] = "process"
    """``process``: jobs run in worker processes (parallel, isolated). ``thread``: in-process."""
    api_cors_origins: list[str] = Field(default_factory=lambda: ["http://localhost:8501"])
    """Browser origins allowed to call the API (the Streamlit dashboard server-side needs none)."""
    api_token: SecretStr | None = None
    """Bearer token every API call must send (``Authorization: Bearer ...``), except
    ``/health`` and the Kite login redirect / callback. Required when ``LIVE__MODE=live``."""
    session_encryption_key: SecretStr | None = None
    """Optional Fernet key; when set, the cached Kite session file is encrypted at rest.
    Generate one with ``backtestlab live gen-key``."""
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    log_format: Literal["console", "json"] = "console"
    costs: CostDefaults = Field(default_factory=CostDefaults)
    schedule: ScheduleSettings = Field(default_factory=ScheduleSettings)
    live: LiveSettings = Field(default_factory=LiveSettings)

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

    def kite_app_credentials(self) -> tuple[str, str]:
        """Return (api_key, api_secret), needed for the login flow."""
        values = {"KITE_API_KEY": self.kite_api_key, "KITE_API_SECRET": self.kite_api_secret}
        missing = [k for k, v in values.items() if v is None or not v.get_secret_value()]
        if missing:
            raise MissingCredentialsError(
                f"Set {', '.join(missing)} in .env or the environment (see .env.example)"
            )
        key, secret = (v.get_secret_value() for v in values.values() if v is not None)
        return key, secret

    @property
    def kite_session_file(self) -> Path:
        """Cached daily Kite session (access token + login time), mode 0600."""
        return self.data_dir / ".kite_session.json"

    @property
    def database_path(self) -> Path:
        """Filesystem path of the SQLite metadata database (``sqlite:///path``)."""
        prefix = "sqlite:///"
        if not self.database_url.startswith(prefix):
            raise ValueError(f"DATABASE_URL must start with {prefix!r}, got {self.database_url!r}")
        return Path(self.database_url.removeprefix(prefix))

    @property
    def results_url(self) -> str:
        return self.results_database_url or f"sqlite:///{self.data_dir / 'results.db'}"

    @property
    def candles_dir(self) -> Path:
        return self.data_dir / "candles"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
