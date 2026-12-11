from __future__ import annotations

import os
import logging
import re
from typing import Annotated
from uuid import UUID
from urllib.parse import urlsplit

import requests
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:
    pass

from api.network import add_host_to_no_proxy

add_host_to_no_proxy(os.getenv("SUPABASE_URL", ""))

from api.keys import PermissionCheckError, verify_binance_permissions, verify_bybit_permissions
from api import market as market_data
from api.plans import enforce_plan
from api.schemas import KeyIn, SettingsIn, SettingsPatch, StartIn
from api.security import encrypt_secret
from api.telegram import (
    disconnect_chat,
    generate_connect_code,
    process_start_update,
    valid_bot_username,
    webhook_secret_matches,
)

app = FastAPI(title="Kairos Trade API")
log = logging.getLogger("kairos.api")


def configured_cors_origins() -> list[str]:
    raw = os.getenv("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173")
    origins = []
    for candidate in raw.split(","):
        origin = candidate.strip().rstrip("/")
        parsed = urlsplit(origin)
        if (parsed.scheme in ("http", "https") and parsed.netloc and not parsed.path
                and not parsed.query and not parsed.fragment and "*" not in origin):
            origins.append(origin)
    return list(dict.fromkeys(origins))


app.add_middleware(
    CORSMiddleware,
    allow_origins=configured_cors_origins(),
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
    max_age=600,
)


def env(name: str) -> str:
    value = os.getenv(name, "")
    if not value:
        raise HTTPException(503, f"Server is missing {name}")
    return value.rstrip("/")


def db(method: str, table: str, *, params=None, body=None, prefer=None):
    """Server-only Supabase REST access. Callers must always include owner filters."""
    url, service = env("SUPABASE_URL"), env("SUPABASE_SERVICE_KEY")
    headers = {"apikey": service, "Authorization": f"Bearer {service}", "Content-Type": "application/json"}
    if prefer:
        headers["Prefer"] = prefer
    try:
        response = requests.request(method, f"{url}/rest/v1/{table}", headers=headers,
                                    params=params, json=body, timeout=15)
        if response.status_code >= 300:
            raise HTTPException(502, "Database request failed")
        return response.json() if response.content else None
    except requests.RequestException:
        raise HTTPException(502, "Database request failed") from None
    except ValueError:
        raise HTTPException(502, "Database response was invalid") from None


def current_user(authorization: Annotated[str | None, Header()] = None) -> dict:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(401, "Supabase bearer token required")
    token = authorization.split(" ", 1)[1].strip()
    if not token:
        raise HTTPException(401, "Supabase bearer token required")
    base_url, service_key = env("SUPABASE_URL"), env("SUPABASE_SERVICE_KEY")
    try:
        response = requests.get(f"{base_url}/auth/v1/user", headers={
            "apikey": service_key, "Authorization": f"Bearer {token}"}, timeout=10)
        user_id = response.json().get("id") if response.status_code == 200 else None
        # Supabase Auth verifies the JWT signature and expiry. Never use an ID
        # supplied by a request body, query parameter, or unverified JWT claim.
        if not user_id:
            raise HTTPException(401, "Invalid Supabase access token")
        return {"id": str(UUID(user_id))}
    except HTTPException:
        raise
    except requests.RequestException:
        raise HTTPException(503, "Supabase authentication is unavailable") from None
    except Exception:
        raise HTTPException(401, "Invalid Supabase access token") from None


User = Annotated[dict, Depends(current_user)]


def own_row(user: dict, table: str, **extra):
    filters = {"user_id": f"eq.{user['id']}", "select": "*"}
    filters.update(extra)
    rows = db("GET", table, params=filters) or []
    return rows[0] if rows else None


def profile(user: dict) -> dict:
    row = own_row(user, "profiles")
    if row:
        return row
    rows = db("POST", "profiles", body={"user_id": user["id"]}, prefer="return=representation") or []
    return rows[0] if rows else {"user_id": user["id"], "plan": "demo"}


def check_key(exchange: str, mode: str, key: str, secret: str) -> None:
    """Validate credentials and require affirmative trading-only permissions."""
    import ccxt

    client = getattr(ccxt, exchange)({"apiKey": key, "secret": secret, "enableRateLimit": True})
    client.verbose = False
    if mode == "demo":
        if exchange == "bybit":
            client.enable_demo_trading(True)
        else:
            client.set_sandbox_mode(True)
    try:
        client.load_markets()
        client.fetch_balance()
        if exchange == "bybit":
            verify_bybit_permissions(client.privateGetV5UserQueryApi())
        else:
            verify_binance_permissions(client.sapiGetAccountApiRestrictions())
    finally:
        close = getattr(client, "close", None)
        if close:
            try:
                close()
            except Exception:
                pass


def key_failure_message(exc: Exception) -> str:
    names = {cls.__name__ for cls in type(exc).__mro__}
    label = type(exc).__name__
    log.warning("Exchange key validation failed (%s)", label)
    if names & {"AuthenticationError", "PermissionDenied"}:
        hint = ("the exchange rejected this key. Check the key and secret, that it is a DEMO-trading "
                "key made inside the exchange's demo mode, and that any IP restriction allows this machine")
    elif "InvalidNonce" in names:
        hint = "your computer's clock is out of sync with the exchange; sync your system time"
    elif names & {"NetworkError", "RequestTimeout", "ExchangeNotAvailable"}:
        hint = "the exchange could not be reached from the API server; check internet or VPN"
    elif names & {"DDoSProtection", "RateLimitExceeded"}:
        hint = "the exchange is rate limiting this machine; wait a minute and try again"
    else:
        hint = "see the API terminal for the error type"
    return f"Exchange key validation failed ({label}): {hint}"


@app.exception_handler(RequestValidationError)
async def sanitized_validation_error(_request: Request, exc: RequestValidationError):
    # Pydantic's `input` field can contain exchange secrets; omit it from 422s.
    detail = [
        {"loc": list(error.get("loc", ())), "msg": error.get("msg", "Invalid value"),
         "type": error.get("type", "value_error")}
        for error in exc.errors()
    ]
    return JSONResponse(status_code=422, content={"detail": detail})


@app.post("/exchange-keys")
def save_key(payload: KeyIn, user: User):
    try:
        enforce_plan(profile(user)["plan"], payload.mode, payload.mode, payload.confirm)
    except ValueError as exc:
        raise HTTPException(403, str(exc)) from None

    key = payload.key.get_secret_value()
    secret = payload.secret.get_secret_value()
    try:
        check_key(payload.exchange, payload.mode, key, secret)
    except PermissionCheckError as exc:
        raise HTTPException(400, str(exc)) from None
    except Exception as exc:
        # Exception messages can contain signed request details; report only safe class-based hints.
        raise HTTPException(400, key_failure_message(exc)) from None

    last4 = key[-4:]
    try:
        body = {
            "user_id": user["id"], "exchange": payload.exchange, "mode": payload.mode,
            "encrypted_key": encrypt_secret(key), "encrypted_secret": encrypt_secret(secret),
            "last4": last4,
        }
    except ValueError:
        raise HTTPException(503, "Exchange key encryption is not configured") from None
    rows = db("POST", "exchange_keys", params={"on_conflict": "user_id,exchange,mode"},
              body=body, prefer="resolution=merge-duplicates,return=representation") or []
    if not rows:
        raise HTTPException(502, "Exchange key could not be saved")
    row = rows[0]
    return {"id": row["id"], "exchange": payload.exchange, "mode": payload.mode, "last4": last4}


@app.get("/exchange-keys")
def list_keys(user: User):
    return db("GET", "exchange_keys", params={
        "user_id": f"eq.{user['id']}", "select": "id,exchange,mode,last4,created_at",
        "order": "created_at.desc",
    }) or []


@app.delete("/exchange-keys/{key_id}")
def delete_key(key_id: UUID, user: User):
    rows = db("DELETE", "exchange_keys", params={
        "id": f"eq.{key_id}", "user_id": f"eq.{user['id']}", "select": "id",
    }, prefer="return=representation") or []
    if not rows:
        raise HTTPException(404, "Exchange key not found")
    return {"deleted": True}


DEFAULT_SETTINGS = {
    "exchange_key_id": None, "symbols": ["BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT", "XRP/USDT"],
    "timeframe": "15m", "stop_loss_pct": 1.5, "take_profit_pct": 3.0,
    "risk_per_trade_pct": 1.0, "max_position_pct": 20.0, "max_open_trades": 3,
    "daily_loss_limit": 300.0, "min_score": 70, "mode": "demo",
    "enabled": False, "emergency_stop": False,
}


@app.get("/settings")
def get_settings(user: User):
    return own_row(user, "bot_settings") or {"user_id": user["id"], **DEFAULT_SETTINGS}


@app.put("/settings")
def put_settings(payload: SettingsIn, user: User):
    key_mode = payload.mode
    if payload.exchange_key_id:
        keys = db("GET", "exchange_keys", params={
            "id": f"eq.{payload.exchange_key_id}", "user_id": f"eq.{user['id']}", "select": "mode",
        }) or []
        if not keys:
            raise HTTPException(400, "Choose an exchange key saved to this account")
        key_mode = keys[0]["mode"]
    try:
        enforce_plan(profile(user)["plan"], payload.mode, key_mode, payload.confirm)
    except ValueError as exc:
        raise HTTPException(403, str(exc)) from None
    if payload.mode == "live" and not payload.exchange_key_id:
        raise HTTPException(400, "Add a live exchange key before saving live settings")
    if payload.enabled and not payload.exchange_key_id:
        raise HTTPException(400, "Add an exchange key before enabling the bot")
    if payload.enabled and payload.emergency_stop:
        raise HTTPException(409, "Clear emergency stop before enabling the bot")

    body = payload.model_dump(mode="json", exclude={"confirm"}) | {"user_id": user["id"]}
    rows = db("POST", "bot_settings", params={"on_conflict": "user_id"}, body=body,
              prefer="resolution=merge-duplicates,return=representation") or []
    saved = rows[0] if rows else own_row(user, "bot_settings")
    if not saved or any(saved.get(field) != value for field, value in body.items()):
        # Never tell the dashboard settings were saved based only on the submitted body.
        raise HTTPException(502, "Settings could not be verified after save")
    return saved


@app.patch("/settings")
def patch_settings(payload: SettingsPatch, user: User):
    current = own_row(user, "bot_settings")
    if not current:
        raise HTTPException(400, "Save settings and an exchange key first")
    supplied = payload.model_dump(mode="json", exclude_unset=True)
    confirm = bool(supplied.pop("confirm", False))
    if not supplied:
        raise HTTPException(422, "At least one settings field is required")

    fields = set(SettingsIn.model_fields) - {"confirm"}
    merged = {key: value for key, value in (DEFAULT_SETTINGS | current | supplied).items() if key in fields}
    try:
        validated = SettingsIn(**merged)
    except Exception:
        # The request model already reports sent-field validation; this handles bad legacy rows.
        raise HTTPException(400, "Existing settings are invalid; save valid settings with PUT") from None

    key_mode = validated.mode
    if validated.exchange_key_id:
        keys = db("GET", "exchange_keys", params={
            "id": f"eq.{validated.exchange_key_id}", "user_id": f"eq.{user['id']}", "select": "mode",
        }) or []
        if not keys:
            raise HTTPException(400, "Choose an exchange key saved to this account")
        key_mode = keys[0]["mode"]
    try:
        enforce_plan(profile(user)["plan"], validated.mode, key_mode, confirm)
    except ValueError as exc:
        raise HTTPException(403, str(exc)) from None
    if validated.mode == "live" and not validated.exchange_key_id:
        raise HTTPException(400, "Add a live exchange key before saving live settings")
    if validated.enabled and not validated.exchange_key_id:
        raise HTTPException(400, "Add an exchange key before enabling the bot")
    if validated.enabled and validated.emergency_stop:
        raise HTTPException(409, "Clear emergency stop before enabling the bot")

    normalized = validated.model_dump(mode="json")
    body = {key: normalized[key] for key in supplied}
    rows = db("PATCH", "bot_settings", params={"user_id": f"eq.{user['id']}"}, body=body,
              prefer="return=representation") or []
    saved = rows[0] if rows else own_row(user, "bot_settings")
    if not saved or any(saved.get(field) != value for field, value in body.items()):
        raise HTTPException(502, "Settings could not be verified after update")
    return saved


def toggle(user: dict, *, enabled: bool, emergency: bool | None = None) -> dict:
    current = own_row(user, "bot_settings")
    if not current:
        raise HTTPException(400, "Save settings and an exchange key first")
    body = {"enabled": enabled}
    if emergency is not None:
        body["emergency_stop"] = emergency
    rows = db("PATCH", "bot_settings", params={"user_id": f"eq.{user['id']}"}, body=body,
              prefer="return=representation") or []
    saved = rows[0] if rows else own_row(user, "bot_settings")
    expected_emergency = emergency if emergency is not None else current.get("emergency_stop", False)
    if (not saved or bool(saved.get("enabled")) != enabled
            or bool(saved.get("emergency_stop")) != bool(expected_emergency)):
        raise HTTPException(502, "Bot state change could not be verified")
    return {"enabled": bool(saved["enabled"]), "emergency_stop": bool(saved["emergency_stop"])}


@app.post("/bot/start")
def start_bot(user: User, payload: StartIn | None = None):
    payload = payload or StartIn()
    settings = own_row(user, "bot_settings")
    if not settings or not settings.get("exchange_key_id"):
        raise HTTPException(400, "Save settings with an exchange key first")
    keys = db("GET", "exchange_keys", params={
        "id": f"eq.{settings['exchange_key_id']}", "user_id": f"eq.{user['id']}", "select": "mode",
    }) or []
    try:
        enforce_plan(profile(user)["plan"], settings.get("mode", "demo"),
                     keys[0]["mode"] if keys else "", payload.confirm)
    except ValueError as exc:
        raise HTTPException(403, str(exc)) from None
    if settings.get("emergency_stop"):
        raise HTTPException(409, "Clear emergency stop before starting")
    return toggle(user, enabled=True)


@app.post("/bot/stop")
def stop_bot(user: User):
    return toggle(user, enabled=False)


@app.post("/bot/emergency-stop")
def emergency_stop(user: User):
    return toggle(user, enabled=False, emergency=True)


@app.get("/trades")
def trades(user: User, limit: Annotated[int, Query(ge=1, le=500)] = 100,
           offset: Annotated[int, Query(ge=0)] = 0):
    return db("GET", "trades", params={
        "user_id": f"eq.{user['id']}", "select": "*", "order": "opened_at.desc",
        "limit": limit, "offset": offset,
    }) or []


@app.get("/status")
def status(user: User):
    heartbeat = own_row(user, "bot_heartbeats") or {
        "user_id": user["id"], "status": "offline", "last_seen": None, "halt_reason": None,
    }
    settings = own_row(user, "bot_settings")
    heartbeat["enabled"] = bool(settings and settings.get("enabled"))
    heartbeat["emergency_stop"] = bool(settings and settings.get("emergency_stop"))
    return heartbeat


@app.get("/market/candles")
def market_candles(
    _user: User,
    symbol: Annotated[str, Query(pattern=r"^[A-Z0-9]{2,12}/[A-Z0-9]{2,12}$")],
    timeframe: Annotated[str, Query(pattern=r"^(5m|15m|30m|1h|4h)$")] = "15m",
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
):
    # These intervals match the options exposed by the existing settings form.
    try:
        candles = market_data.get_candles(symbol, timeframe, limit)
    except Exception as exc:
        log.warning("Market candle fetch failed (%s)", type(exc).__name__)
        raise HTTPException(502, "Price data is temporarily unavailable") from None
    return {"symbol": symbol, "timeframe": timeframe, "candles": candles}


@app.post("/telegram/connect")
def telegram_connect(user: User):
    username = env("TELEGRAM_BOT_USERNAME").lstrip("@")
    if not valid_bot_username(username):
        raise HTTPException(503, "TELEGRAM_BOT_USERNAME is invalid")
    code_row = generate_connect_code(user["id"])
    db("DELETE", "telegram_connect_codes", params={"user_id": f"eq.{user['id']}"})
    db("POST", "telegram_connect_codes", body=code_row)
    return {
        "url": f"https://t.me/{username}?start={code_row['code']}",
        "expires_in_seconds": 600,
    }


@app.delete("/telegram")
def telegram_disconnect(user: User):
    disconnect_chat(db, user["id"])
    return {"connected": False}


@app.get("/telegram/status")
def telegram_status(user: User):
    """Return safe health details for the shared bot without exposing its URL or token."""
    if os.getenv("TELEGRAM_MODE", "").strip().lower() == "polling":
        return {
            "bot_reachable": True,
            "webhook_configured": True,
            "webhook_uses_https": True,
            "webhook_route_matches": True,
            "last_webhook_error_code": None,
            "pending_updates": 0,
            "delivery": "polling",
        }
    token = env("TELEGRAM_BOT_TOKEN")
    try:
        response = requests.get(
            f"https://api.telegram.org/bot{token}/getWebhookInfo", timeout=8,
        )
        payload = response.json()
    except (requests.RequestException, ValueError):
        raise HTTPException(503, "Telegram status is temporarily unavailable") from None
    result = payload.get("result") if isinstance(payload, dict) else None
    if response.status_code >= 300 or not isinstance(result, dict) or not payload.get("ok"):
        raise HTTPException(503, "Telegram status is temporarily unavailable")

    webhook_url = str(result.get("url") or "")
    parsed = urlsplit(webhook_url)
    error_message = str(result.get("last_error_message") or "")
    error_match = re.search(r"\b([1-5][0-9]{2})\b", error_message)
    try:
        pending_updates = max(0, int(result.get("pending_update_count", 0)))
    except (TypeError, ValueError):
        pending_updates = 0
    return {
        "bot_reachable": True,
        "webhook_configured": bool(webhook_url),
        "webhook_uses_https": parsed.scheme == "https",
        "webhook_route_matches": parsed.path.rstrip("/").endswith("/telegram/webhook"),
        "last_webhook_error_code": int(error_match.group(1)) if error_match else None,
        "pending_updates": pending_updates,
    }


def send_telegram_reply(chat_id: str | int, text: str) -> None:
    """Send via the one server-configured bot, keeping its token out of logs/errors."""
    token = env("TELEGRAM_BOT_TOKEN")
    try:
        response = requests.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": text}, timeout=10,
        )
        if response.status_code >= 300:
            log.warning("Telegram webhook reply failed (HTTP %d)", response.status_code)
    except Exception as exc:
        # The exception can include the URL containing the bot token.
        log.warning("Telegram webhook reply failed (%s)", type(exc).__name__)


@app.post("/telegram/webhook")
def telegram_webhook(
    update: dict,
    secret_token: Annotated[str | None, Header(alias="X-Telegram-Bot-Api-Secret-Token")] = None,
):
    expected_secret = env("TELEGRAM_WEBHOOK_SECRET")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", expected_secret):
        raise HTTPException(503, "TELEGRAM_WEBHOOK_SECRET is invalid")
    if not webhook_secret_matches(secret_token, expected_secret):
        raise HTTPException(403, "Invalid Telegram webhook secret")

    result, chat_id = process_start_update(db, update)
    if result == "invalid":
        send_telegram_reply(chat_id, "This link has expired. Generate a new one in Settings.")
    elif result == "connected":
        send_telegram_reply(chat_id, "Connected")
    return {"ok": True}


