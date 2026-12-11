from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # dotenv is optional
    pass


def _env(name: str, default: str) -> str:
    return os.getenv(name, default).split("#")[0].strip()


@dataclass
class Config:
    mode: str = "sim"  # sim | demo (live is blocked in Phase 1)
    exchange: str = "binance"
    api_key: str = ""
    api_secret: str = ""
    symbols: list[str] = field(default_factory=lambda: [
        "BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT", "XRP/USDT"
    ])
    timeframe: str = "15m"
    loop_seconds: int = 30
    recv_window_ms: int = 20000
    stop_loss_pct: float = 1.5
    take_profit_pct: float = 3.0
    risk_per_trade_pct: float = 1.0
    max_position_pct: float = 20.0
    max_open_trades: int = 3
    daily_loss_limit: float = 300.0
    min_score: int = 70
    fee_rate: float = 0.001
    close_on_exit: bool = False
    data_dir: Path = Path("data")
    store: str = "jsonl"
    supabase_url: str = ""
    supabase_key: str = ""
    user_id: str = ""
    telegram_token: str = ""
    telegram_chat_id: str = ""
    plan: str = "demo"
    allow_live: bool = False
    live_confirmed: bool = False

    @property
    def quote(self) -> str:
        return self.symbols[0].split("/")[1]

    @classmethod
    def from_env(cls) -> "Config":
        cfg = cls(
            mode=_env("MODE", "sim").lower(),
            exchange=_env("EXCHANGE", "binance").lower(),
            api_key=_env("API_KEY", ""),
            api_secret=_env("API_SECRET", ""),
            symbols=[s.strip().upper() for s in _env(
                "SYMBOLS", "BTC/USDT,ETH/USDT,SOL/USDT,BNB/USDT,XRP/USDT"
            ).split(",") if s.strip()],
            timeframe=_env("TIMEFRAME", "15m"),
            loop_seconds=int(_env("LOOP_SECONDS", "30")),
            recv_window_ms=int(_env("RECV_WINDOW_MS", "20000")),
            stop_loss_pct=float(_env("STOP_LOSS_PCT", "1.5")),
            take_profit_pct=float(_env("TAKE_PROFIT_PCT", "3.0")),
            risk_per_trade_pct=float(_env("RISK_PER_TRADE_PCT", "1.0")),
            max_position_pct=float(_env("MAX_POSITION_PCT", "20")),
            max_open_trades=int(_env("MAX_OPEN_TRADES", "3")),
            daily_loss_limit=float(_env("DAILY_LOSS_LIMIT", "300")),
            min_score=int(_env("MIN_SCORE", "70")),
            fee_rate=float(_env("FEE_RATE", "0.001")),
            close_on_exit=_env("CLOSE_ON_EXIT", "false").lower() in ("1", "true", "yes"),
            data_dir=Path(_env("DATA_DIR", "data")),
            store=_env("STORE", "jsonl").lower(),
            supabase_url=_env("SUPABASE_URL", "").rstrip("/"),
            supabase_key=_env("SUPABASE_SERVICE_KEY", ""),
            user_id=_env("USER_ID", ""),
            telegram_token=_env("TELEGRAM_BOT_TOKEN", ""),
            telegram_chat_id=_env("TELEGRAM_CHAT_ID", ""),
        )
        cfg.validate()
        return cfg

    @classmethod
    def from_user(cls, settings_row: dict, decrypted_key: str, decrypted_secret: str,
                  *, exchange: str = "binance", plan: str = "demo", allow_live: bool | None = None,
                  live_confirmed: bool = False) -> "Config":
        """Build the engine configuration from a database settings row and in-memory credentials."""
        cfg = cls(
            mode=settings_row.get("mode", "demo"), exchange=exchange,
            api_key=decrypted_key, api_secret=decrypted_secret,
            symbols=list(settings_row["symbols"]), timeframe=settings_row.get("timeframe", "15m"),
            stop_loss_pct=float(settings_row["stop_loss_pct"]),
            take_profit_pct=float(settings_row["take_profit_pct"]),
            risk_per_trade_pct=float(settings_row["risk_per_trade_pct"]),
            max_position_pct=float(settings_row.get("max_position_pct", 100)),
            max_open_trades=int(settings_row["max_open_trades"]),
            daily_loss_limit=float(settings_row["daily_loss_limit"]),
            min_score=int(settings_row["min_score"]), plan=plan,
            allow_live=(os.getenv("ALLOW_LIVE", "false").lower() in ("1", "true", "yes")) if allow_live is None else allow_live,
            live_confirmed=live_confirmed,
        )
        cfg.validate()
        return cfg

    def validate(self) -> None:
        if self.mode not in ("sim", "demo", "live"):
            raise ValueError("MODE must be 'sim', 'demo' or 'live'.")
        self.validate_live_access()
        if not self.symbols or any("/" not in s for s in self.symbols):
            raise ValueError("SYMBOLS must look like BTC/USDT,ETH/USDT")
        if len({s.split("/")[1] for s in self.symbols}) != 1:
            raise ValueError("All symbols must share the same quote currency")
        if not (0 < self.stop_loss_pct < 50):
            raise ValueError("STOP_LOSS_PCT must be between 0 and 50")
        if self.take_profit_pct <= 0:
            raise ValueError("TAKE_PROFIT_PCT must be above 0")
        if not (0 < self.risk_per_trade_pct <= 5):
            raise ValueError("RISK_PER_TRADE_PCT must be between 0 and 5")
        if not (0 < self.max_position_pct <= 100):
            raise ValueError("MAX_POSITION_PCT must be between 0 and 100")
        if not (1 <= self.max_open_trades <= 10) or self.daily_loss_limit <= 0:
            raise ValueError("MAX_OPEN_TRADES must be between 1 and 10 and DAILY_LOSS_LIMIT > 0")
        if not (0 <= self.min_score <= 100):
            raise ValueError("MIN_SCORE must be between 0 and 100")
        if self.mode in ("demo", "live") and not (self.api_key and self.api_secret):
            raise ValueError("exchange mode needs API credentials")
        if self.store == "supabase" and not (self.supabase_url and self.supabase_key and self.user_id):
            raise ValueError("STORE=supabase needs SUPABASE_URL, SUPABASE_SERVICE_KEY and USER_ID")

    def validate_live_access(self) -> None:
        """Recheck live authorization at the exchange-client construction boundary."""
        server_allows_live = os.getenv("ALLOW_LIVE", "false").lower() in ("1", "true", "yes")
        if self.mode == "live" and not (
            self.plan in ("pro", "elite") and self.allow_live and server_allows_live and self.live_confirmed
        ):
            raise ValueError("live trading requires a Pro/Elite plan, server allow flag and explicit confirmation")
