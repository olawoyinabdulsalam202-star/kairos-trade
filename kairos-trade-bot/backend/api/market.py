"""Public exchange market data with a short, process-local cache."""
from __future__ import annotations

import os
import threading
import time


_CACHE_SECONDS = 10
_cache: dict[tuple[str, str, int], tuple[float, list[list[float]]]] = {}
_cache_lock = threading.Lock()
_client_lock = threading.Lock()
_client = None
_client_exchange: str | None = None


def _exchange_client():
    global _client, _client_exchange
    exchange_name = os.getenv("EXCHANGE", "bybit").strip().lower()
    if exchange_name not in {"bybit", "binance"}:
        raise ValueError("unsupported public market exchange")
    with _client_lock:
        if _client is None or _client_exchange != exchange_name:
            import ccxt

            _client = getattr(ccxt, exchange_name)({
                "enableRateLimit": True,
                "timeout": 10000,
            })
            _client_exchange = exchange_name
        return _client


def fetch_ohlcv(symbol: str, timeframe: str, limit: int) -> list[list[float]]:
    """Fetch public OHLCV, including the exchange's still-forming latest candle."""
    return _exchange_client().fetch_ohlcv(symbol, timeframe, limit=limit)


def get_candles(symbol: str, timeframe: str, limit: int) -> list[list[float]]:
    key = (symbol, timeframe, limit)
    now = time.monotonic()
    with _cache_lock:
        cached = _cache.get(key)
        if cached and now - cached[0] < _CACHE_SECONDS:
            return [row[:] for row in cached[1]]
        # Serialize cache misses, including the fetch, so concurrent dashboard requests
        # for the same market do not multiply public exchange requests.
        rows = fetch_ohlcv(symbol, timeframe, limit)
        candles = [list(row[:6]) for row in rows]
        _cache[key] = (time.monotonic(), candles)
        return [row[:] for row in candles]


def clear_candle_cache() -> None:
    """Clear the candle cache; intended for deterministic tests."""
    with _cache_lock:
        _cache.clear()
