from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator


class InputModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class KeyIn(InputModel):
    exchange: str
    mode: str = "demo"
    key: SecretStr = Field(min_length=1, max_length=512, repr=False)
    secret: SecretStr = Field(min_length=1, max_length=512, repr=False)
    confirm: bool = False

    @field_validator("exchange")
    @classmethod
    def valid_exchange(cls, value: str) -> str:
        if value not in ("bybit", "binance"):
            raise ValueError("exchange must be bybit or binance")
        return value

    @field_validator("mode")
    @classmethod
    def valid_mode(cls, value: str) -> str:
        if value not in ("demo", "live"):
            raise ValueError("mode must be demo or live")
        return value


class SettingsIn(InputModel):
    exchange_key_id: UUID | None = None
    symbols: list[str] = Field(min_length=1, max_length=30)
    timeframe: str = Field(default="15m", min_length=1, max_length=20)
    stop_loss_pct: float = Field(gt=0, lt=50)
    take_profit_pct: float = Field(gt=0)
    risk_per_trade_pct: float = Field(gt=0, le=5)
    max_position_pct: float = Field(gt=0, le=100)
    max_open_trades: int = Field(ge=1, le=10)
    daily_loss_limit: float = Field(gt=0)
    min_score: int = Field(ge=0, le=100)
    mode: str = "demo"
    enabled: bool = False
    emergency_stop: bool = False
    confirm: bool = False

    @field_validator("symbols")
    @classmethod
    def valid_symbols(cls, values: list[str]) -> list[str]:
        symbols = [symbol.strip().upper() for symbol in values]
        if any(not symbol or "/" not in symbol or
               any(not part or not part.replace("-", "").isalnum() for part in symbol.split("/", 1))
               for symbol in symbols):
            raise ValueError("symbols must look like BTC/USDT")
        if len({symbol.split("/", 1)[1] for symbol in symbols}) != 1:
            raise ValueError("all symbols must share the same quote currency")
        return symbols

    @field_validator("mode")
    @classmethod
    def valid_mode(cls, value: str) -> str:
        if value not in ("demo", "live"):
            raise ValueError("mode must be demo or live")
        return value


class SettingsPatch(InputModel):
    exchange_key_id: UUID | None = None
    symbols: list[str] | None = Field(default=None, min_length=1, max_length=30)
    timeframe: str | None = Field(default=None, min_length=1, max_length=20)
    stop_loss_pct: float | None = Field(default=None, gt=0, lt=50)
    take_profit_pct: float | None = Field(default=None, gt=0)
    risk_per_trade_pct: float | None = Field(default=None, gt=0, le=5)
    max_position_pct: float | None = Field(default=None, gt=0, le=100)
    max_open_trades: int | None = Field(default=None, ge=1, le=10)
    daily_loss_limit: float | None = Field(default=None, gt=0)
    min_score: int | None = Field(default=None, ge=0, le=100)
    mode: str | None = None
    enabled: bool | None = None
    emergency_stop: bool | None = None
    confirm: bool | None = None

    @field_validator("symbols", "timeframe", "stop_loss_pct", "take_profit_pct",
                     "risk_per_trade_pct", "max_position_pct", "max_open_trades",
                     "daily_loss_limit", "min_score", "mode", "enabled", "emergency_stop", "confirm",
                     mode="before")
    @classmethod
    def reject_null_values(cls, value):
        if value is None:
            raise ValueError("null is not allowed for this settings field")
        return value

    @field_validator("symbols")
    @classmethod
    def valid_symbols(cls, values: list[str] | None) -> list[str] | None:
        if values is None:
            return values
        return SettingsIn.valid_symbols(values)

    @field_validator("mode")
    @classmethod
    def valid_mode(cls, value: str | None) -> str | None:
        if value is not None and value not in ("demo", "live"):
            raise ValueError("mode must be demo or live")
        return value


class StartIn(InputModel):
    confirm: bool = False
