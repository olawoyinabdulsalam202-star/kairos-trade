import base64
import importlib
import os
import sys
import types

import pytest

from api.plans import enforce_plan
from api.security import decrypt_secret, encrypt_secret
from api.telegram import telegram_code_is_valid
from api.keys import (
    PermissionCheckError,
    reject_withdrawal_permissions,
    verify_binance_permissions,
    verify_bybit_permissions,
)
from datetime import datetime, timedelta, timezone


def test_encryption_round_trip_and_random_nonce():
    key = base64.urlsafe_b64encode(b"k" * 32).decode()
    one = encrypt_secret("never-display-this", key)
    two = encrypt_secret("never-display-this", key)
    assert one != two
    assert decrypt_secret(one, key) == "never-display-this"


def test_demo_plan_cannot_save_live():
    with pytest.raises(ValueError):
        enforce_plan("demo", "live", "live", True)


def test_live_requires_server_flag_and_confirm(monkeypatch):
    monkeypatch.setenv("ALLOW_LIVE", "true")
    with pytest.raises(ValueError):
        enforce_plan("pro", "live", "live", False)
    enforce_plan("elite", "live", "live", True)


def test_demo_plan_must_use_demo_key():
    with pytest.raises(ValueError):
        enforce_plan("demo", "demo", "live", False)


def test_frontend_cors_configuration_rejects_wildcards_and_non_origins(monkeypatch):
    from api.app import configured_cors_origins

    # Import the app under its normal environment before testing alternate input.
    monkeypatch.setenv("CORS_ORIGINS", "https://app.example.com, *, javascript:alert(1), https://other.example/path")
    assert configured_cors_origins() == ["https://app.example.com"]


def test_frontend_cors_preflight_allows_only_configured_local_app_origin():
    import asyncio
    from api.app import app

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": "OPTIONS", "scheme": "http", "path": "/settings", "raw_path": b"/settings",
        "root_path": "", "query_string": b"", "server": ("localhost", 80),
        "client": ("127.0.0.1", 12345),
        "headers": [(b"origin", b"http://localhost:5173"),
                    (b"access-control-request-method", b"GET"),
                    (b"access-control-request-headers", b"authorization")],
    }
    messages = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    asyncio.run(app(scope, receive, send))
    response = messages[0]
    headers = {key.decode().lower(): value.decode() for key, value in response["headers"]}
    assert response["status"] == 200
    assert headers.get("access-control-allow-origin") == "http://localhost:5173", headers
    assert "authorization" in headers["access-control-allow-headers"].lower()


def test_live_config_rechecks_server_flag_at_client_boundary(monkeypatch):
    from bot.config import Config

    monkeypatch.setenv("ALLOW_LIVE", "true")
    settings = {
        "mode": "live", "symbols": ["BTC/USDT"], "timeframe": "15m",
        "stop_loss_pct": 1.5, "take_profit_pct": 3, "risk_per_trade_pct": 1,
        "max_position_pct": 20, "max_open_trades": 3,
        "daily_loss_limit": 300, "min_score": 70,
    }
    cfg = Config.from_user(settings, "key", "secret", exchange="bybit", plan="pro",
                           allow_live=True, live_confirmed=True)
    monkeypatch.setenv("ALLOW_LIVE", "false")
    with pytest.raises(ValueError, match="live trading"):
        cfg.validate_live_access()


def test_telegram_connect_code_expiry():
    now = datetime.now(timezone.utc)
    assert telegram_code_is_valid({"expires_at": (now + timedelta(minutes=10)).isoformat()}, now)
    assert not telegram_code_is_valid({"expires_at": (now - timedelta(seconds=1)).isoformat()}, now)
    assert not telegram_code_is_valid({"expires_at": (now + timedelta(minutes=1)).isoformat(), "used_at": "now"}, now)


def test_withdrawal_permissions_are_rejected():
    with pytest.raises(ValueError, match="withdrawal"):
        reject_withdrawal_permissions({"permissions": ["Spot", "Wallet", "Withdraw"]})
    with pytest.raises(ValueError, match="withdrawal"):
        reject_withdrawal_permissions({"enableWithdrawals": True})
    verify_binance_permissions({
        "enableWithdrawals": False, "enableInternalTransfer": False,
        "permitsUniversalTransfer": False, "enableReading": True,
        "enableSpotAndMarginTrading": True,
    })


def test_exchange_permission_checks_fail_closed():
    verify_bybit_permissions({"result": {
        "readOnly": 0, "permissions": {"Spot": ["SpotTrade"], "Wallet": []},
    }})
    with pytest.raises(PermissionCheckError):
        verify_binance_permissions({
            "enableWithdrawals": False, "enableInternalTransfer": False,
            "permitsUniversalTransfer": False, "enableReading": True,
            "enableSpotAndMarginTrading": True,
        } | {"enableInternalTransfer": True})
    with pytest.raises(PermissionCheckError, match="withdrawal"):
        verify_bybit_permissions({"result": {
            "readOnly": False,
            "permissions": {"Spot": ["SpotTrade"], "Wallet": ["Withdraw"]},
        }})
    with pytest.raises(PermissionCheckError):
        verify_bybit_permissions({"result": {"readOnly": False}})


def test_bybit_demo_key_accepts_documented_empty_permission_groups(monkeypatch):
    """Demo uses query-api too; newer empty scopes must not look like unknown grants."""
    pytest.importorskip("fastapi")
    api_module = importlib.import_module("api.app")
    details = {"retCode": 0, "result": {
        "readOnly": 0,
        "permissions": {
            "Spot": ["SpotTrade"], "Wallet": [], "ContractTrade": [],
            "Options": [], "Derivatives": [], "Exchange": [], "Earn": [],
            "FiatP2P": [], "FiatBitPay": [], "FiatConvertBroker": [],
            "FiatGlobalPay": [], "BitCard": [], "ByXPost": [],
            "Affiliate": [], "BlockTrade": [], "NFT": [],
            "CopyTrading": [], "Compliance": [],
        },
    }}

    class FakeBybit:
        def __init__(self, _config):
            self.verbose = False
            self.demo_enabled = False
        def enable_demo_trading(self, enabled):
            self.demo_enabled = enabled
        def load_markets(self):
            return {}
        def fetch_balance(self):
            return {}
        def privateGetV5UserQueryApi(self):
            assert self.demo_enabled is expected_demo
            return details
        def close(self):
            pass

    expected_demo = True
    monkeypatch.setitem(sys.modules, "ccxt", types.SimpleNamespace(bybit=FakeBybit))
    api_module.check_key("bybit", "demo", "demo-key", "demo-secret")

    # The same check must still reject a permission response that grants withdrawal.
    details["result"]["permissions"]["Wallet"] = ["Withdraw"]
    with pytest.raises(PermissionCheckError, match="withdrawal"):
        api_module.check_key("bybit", "demo", "demo-key", "demo-secret")
    expected_demo = False
    with pytest.raises(PermissionCheckError, match="withdrawal"):
        api_module.check_key("bybit", "live", "live-key", "live-secret")


def test_settings_schema_enforces_config_bounds():
    pytest.importorskip("pydantic")
    from api.schemas import SettingsIn

    values = {
        "symbols": ["BTC/USDT"], "stop_loss_pct": 1.5, "take_profit_pct": 3,
        "risk_per_trade_pct": 1, "max_position_pct": 20, "max_open_trades": 3,
        "daily_loss_limit": 300, "min_score": 70,
    }
    SettingsIn(**values)
    for field, invalid in (("stop_loss_pct", 50), ("take_profit_pct", 0),
                           ("risk_per_trade_pct", 5.1), ("max_position_pct", 101),
                           ("max_open_trades", 11), ("daily_loss_limit", 0),
                           ("min_score", 101)):
        with pytest.raises(Exception):
            SettingsIn(**(values | {field: invalid}))


def test_api_scopes_reads_and_deletes_to_authenticated_user(monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient
    api_module = importlib.import_module("api.app")

    user_a = "00000000-0000-4000-8000-000000000001"
    user_b = "00000000-0000-4000-8000-000000000002"
    key_b = "00000000-0000-4000-8000-0000000000bb"
    monkeypatch.setenv("SUPABASE_URL", "https://unit-test.supabase.co")
    monkeypatch.setenv("SUPABASE_SERVICE_KEY", "server-test-key")
    headers_to_ids = {"token-a": user_a, "token-b": user_b}
    rows = {
        "bot_settings": [
            {"user_id": user_a, "min_score": 60}, {"user_id": user_b, "min_score": 90},
        ],
        "exchange_keys": [{"id": key_b, "user_id": user_b}],
    }

    class AuthResponse:
        status_code = 200

        def __init__(self, user_id):
            self.user_id = user_id

        def json(self):
            return {"id": self.user_id}

    monkeypatch.setattr(api_module.requests, "get", lambda url, headers, timeout:
                        AuthResponse(headers_to_ids[headers["Authorization"].split()[-1]]))
    calls = []

    def fake_db(method, table, *, params=None, body=None, prefer=None):
        calls.append((method, table, params, body))
        if method == "GET":
            return [row for row in rows.get(table, [])
                    if row.get("user_id") == params.get("user_id", "").removeprefix("eq.")]
        if method == "DELETE":
            matches = [row for row in rows.get(table, [])
                       if row.get("id") == params.get("id", "").removeprefix("eq.")
                       and row.get("user_id") == params.get("user_id", "").removeprefix("eq.")]
            for row in matches:
                rows[table].remove(row)
            return matches
        if method == "PATCH":
            matches = [row for row in rows.get(table, [])
                       if row.get("user_id") == params.get("user_id", "").removeprefix("eq.")]
            for row in matches:
                row.update(body)
            return matches
        return []

    monkeypatch.setattr(api_module, "db", fake_db)
    monkeypatch.setattr(api_module, "profile", lambda _user: {"plan": "demo"})
    client = TestClient(api_module.app)
    response_a = client.get("/settings", headers={"Authorization": "Bearer token-a"})
    response_b = client.get("/settings", headers={"Authorization": "Bearer token-b"})
    assert response_a.json()["min_score"] == 60
    assert response_b.json()["min_score"] == 90
    denied_delete = client.delete(f"/exchange-keys/{key_b}", headers={"Authorization": "Bearer token-a"})
    assert denied_delete.status_code == 404
    denied_key_assignment = client.put("/settings", headers={"Authorization": "Bearer token-a"}, json={
        "exchange_key_id": key_b, "symbols": ["BTC/USDT"], "stop_loss_pct": 1.5,
        "take_profit_pct": 3, "risk_per_trade_pct": 1, "max_position_pct": 20,
        "max_open_trades": 3, "daily_loss_limit": 300, "min_score": 70,
    })
    assert denied_key_assignment.status_code == 400
    denied_live = client.put("/settings", headers={"Authorization": "Bearer token-a"}, json={
        "symbols": ["BTC/USDT"], "stop_loss_pct": 1.5, "take_profit_pct": 3,
        "risk_per_trade_pct": 1, "max_position_pct": 20, "max_open_trades": 3,
        "daily_loss_limit": 300, "min_score": 70, "mode": "live", "confirm": True,
    })
    assert denied_live.status_code == 403
    assert "demo plan" in denied_live.json()["detail"]
    leaked_secret = "SECRET-SENTINEL-DO-NOT-RETURN"
    invalid_key = client.post("/exchange-keys", headers={"Authorization": "Bearer token-a"}, json={
        "exchange": "bybit", "key": {"invalid": leaked_secret}, "secret": "secret",
    })
    assert invalid_key.status_code == 422
    assert leaked_secret not in invalid_key.text
    assert [call[2].get("user_id") for call in calls] == [
        f"eq.{user_a}", f"eq.{user_b}", f"eq.{user_a}", f"eq.{user_a}",
    ]

    calls.clear()
    patched = client.patch("/settings", headers={"Authorization": "Bearer token-a"}, json={"min_score": 65})
    assert patched.status_code == 200 and patched.json()["min_score"] == 65
    patch_call = next(call for call in calls if call[0] == "PATCH")
    assert patch_call[3] == {"min_score": 65}
    invalid_patch = client.patch("/settings", headers={"Authorization": "Bearer token-a"},
                                 json={"stop_loss_pct": 50})
    assert invalid_patch.status_code == 422
    symbols_patch = client.patch("/settings", headers={"Authorization": "Bearer token-a"},
                                 json={"symbols": ["eth/usdt"]})
    assert symbols_patch.status_code == 200 and symbols_patch.json()["symbols"] == ["ETH/USDT"]


def test_settings_save_persists_owner_scoped_values_and_allows_demo_start(monkeypatch):
    pytest.importorskip("pydantic")

    api_module = importlib.import_module("api.app")
    user_id = "00000000-0000-4000-8000-000000000001"
    key_id = "00000000-0000-4000-8000-0000000000aa"
    settings_rows = []
    monkeypatch.setattr(api_module, "profile", lambda _user: {"plan": "demo"})

    def fake_db(method, table, *, params=None, body=None, prefer=None):
        if table == "exchange_keys" and method == "GET":
            return [{"mode": "demo"}] if params.get("user_id") == f"eq.{user_id}" else []
        if table == "bot_settings" and method == "GET":
            return [row.copy() for row in settings_rows if row["user_id"] == user_id]
        if table == "bot_settings" and method == "POST":
            settings_rows[:] = [row for row in settings_rows if row["user_id"] != body["user_id"]]
            settings_rows.append(body.copy())
            return [body.copy()]
        if table == "bot_settings" and method == "PATCH":
            for row in settings_rows:
                if row["user_id"] == params["user_id"].removeprefix("eq."):
                    row.update(body)
                    return [row.copy()]
        return []

    monkeypatch.setattr(api_module, "db", fake_db)
    payload = {
        "exchange_key_id": key_id, "symbols": ["BTC/USDT", "ETH/USDT"],
        "timeframe": "15m", "stop_loss_pct": 1.5, "take_profit_pct": 3,
        "risk_per_trade_pct": 1, "max_position_pct": 20, "max_open_trades": 3,
        "daily_loss_limit": 300, "min_score": 75, "mode": "demo",
        "enabled": False, "emergency_stop": False, "confirm": False,
    }
    from api.schemas import SettingsIn, StartIn
    user = {"id": user_id}
    saved = api_module.put_settings(SettingsIn(**payload), user)
    assert saved["min_score"] == 75
    assert api_module.get_settings(user)["user_id"] == user_id
    started = api_module.start_bot(user, StartIn(confirm=False))
    assert started["enabled"] is True
    assert settings_rows[0]["enabled"] is True


@pytest.mark.parametrize("existing", [None, {"user_id": "00000000-0000-4000-8000-000000000001", "min_score": 20}])
def test_settings_save_does_not_claim_success_when_database_did_not_persist(monkeypatch, existing):
    pytest.importorskip("pydantic")
    from fastapi import HTTPException
    from api.schemas import SettingsIn

    api_module = importlib.import_module("api.app")
    monkeypatch.setattr(api_module, "profile", lambda _user: {"plan": "demo"})
    def fake_db(method, table, **_kwargs):
        if method == "POST":
            return []
        return [existing] if method == "GET" and table == "bot_settings" and existing else []
    monkeypatch.setattr(api_module, "db", fake_db)
    payload = SettingsIn(
        symbols=["BTC/USDT"], stop_loss_pct=1.5, take_profit_pct=3,
        risk_per_trade_pct=1, max_position_pct=20, max_open_trades=3,
        daily_loss_limit=300, min_score=70,
    )
    with pytest.raises(HTTPException) as error:
        api_module.put_settings(payload, {"id": "00000000-0000-4000-8000-000000000001"})
    assert error.value.status_code == 502
    assert error.value.detail == "Settings could not be verified after save"
