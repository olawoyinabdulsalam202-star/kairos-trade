import importlib

import pytest


@pytest.fixture
def market_client(monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    api_module = importlib.import_module("api.app")
    api_module.app.dependency_overrides[api_module.current_user] = lambda: {"id": "user-1"}
    api_module.market_data.clear_candle_cache()
    with TestClient(api_module.app) as client:
        yield client, api_module
    api_module.app.dependency_overrides.pop(api_module.current_user, None)
    api_module.market_data.clear_candle_cache()


def test_market_candles_returns_public_exchange_data(market_client, monkeypatch):
    client, api_module = market_client
    candles = [[1730000000000, 100.0, 105.0, 98.0, 103.0, 42.0]]
    calls = []
    monkeypatch.setattr(api_module.market_data, "fetch_ohlcv",
                        lambda symbol, timeframe, limit: calls.append((symbol, timeframe, limit)) or candles)

    response = client.get("/market/candles?symbol=BTC%2FUSDT&timeframe=15m&limit=1")

    assert response.status_code == 200
    assert response.json() == {"symbol": "BTC/USDT", "timeframe": "15m", "candles": candles}
    assert calls == [("BTC/USDT", "15m", 1)]


def test_market_candles_rejects_invalid_symbol(market_client):
    client, _api_module = market_client

    response = client.get("/market/candles?symbol=btc-usdt")

    assert response.status_code == 422


def test_market_candles_rejects_unsupported_timeframe_and_limit(market_client):
    client, _api_module = market_client

    unsupported_timeframe = client.get("/market/candles?symbol=BTC%2FUSDT&timeframe=1m")
    excessive_limit = client.get("/market/candles?symbol=BTC%2FUSDT&limit=201")

    assert unsupported_timeframe.status_code == 422
    assert excessive_limit.status_code == 422


def test_market_candles_cache_avoids_refetch(market_client, monkeypatch):
    client, api_module = market_client
    calls = []
    candles = [[1730000000000, 100, 105, 98, 103, 42]]
    monkeypatch.setattr(api_module.market_data, "fetch_ohlcv",
                        lambda *_args: calls.append(True) or candles)
    url = "/market/candles?symbol=ETH%2FUSDT&timeframe=1h&limit=10"

    first = client.get(url)
    second = client.get(url)

    assert first.status_code == second.status_code == 200
    assert first.json() == second.json()
    assert len(calls) == 1


def test_market_candles_exchange_error_is_generic_and_logs_only_type(market_client, monkeypatch, caplog):
    client, api_module = market_client

    def fail(*_args):
        raise RuntimeError("signed exchange request secret")

    monkeypatch.setattr(api_module.market_data, "fetch_ohlcv", fail)
    caplog.set_level("WARNING", logger="kairos.api")

    response = client.get("/market/candles?symbol=BTC%2FUSDT")

    assert response.status_code == 502
    assert response.json() == {"detail": "Price data is temporarily unavailable"}
    assert "RuntimeError" in caplog.text
    assert "signed exchange request secret" not in caplog.text
