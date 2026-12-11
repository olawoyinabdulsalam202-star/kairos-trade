from __future__ import annotations

import asyncio
import hashlib
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import random
import signal
import time
from pathlib import Path

import requests

from api.security import decrypt_secret
from api.plans import enforce_plan
from api.network import add_host_to_no_proxy
from bot.alerts import Alerts
from bot.config import Config
from bot.engine import Engine
from bot.exchange import CcxtExchange
from bot.http_retry import request_with_retry
from bot.risk import RiskManager
from bot.store import SupabaseStore
from bot.strategy import RuleScorer

add_host_to_no_proxy(os.getenv("SUPABASE_URL", ""))

log = logging.getLogger("kairos.worker")
POLL_SECONDS = max(2, int(os.getenv("POLL_SECONDS", "5")))
ENGINE_RETRY_MAX_SECONDS = 300
EXCHANGE_RECONNECT_AFTER = 3
WORKER_HEALTHCHECK_INTERVAL = max(30, int(os.getenv("WORKER_HEALTHCHECK_INTERVAL", "60")))
WORKER_LOG_MAX_BYTES = 5_000_000
WORKER_LOG_BACKUPS = 3


class JsonLogFormatter(logging.Formatter):
    def format(self, record):
        from datetime import datetime, timezone
        return json.dumps({
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }, ensure_ascii=False)


def configure_worker_logging():
    level_name = os.getenv("LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)
    log_dir = Path(os.getenv("WORKER_LOG_DIR", str(Path(os.getenv("DATA_DIR", "data")) / "logs")))
    log_dir.mkdir(parents=True, exist_ok=True)
    formatter = JsonLogFormatter()
    handlers = [logging.StreamHandler(), RotatingFileHandler(
        log_dir / "worker.log", maxBytes=WORKER_LOG_MAX_BYTES,
        backupCount=WORKER_LOG_BACKUPS, encoding="utf-8",
    )]
    root = logging.getLogger()
    root.setLevel(level)
    for old_handler in list(root.handlers):
        if getattr(old_handler, "_kairos_worker_handler", False):
            root.removeHandler(old_handler)
            old_handler.close()
    for handler in handlers:
        handler._kairos_worker_handler = True
        handler.setFormatter(formatter)
        root.addHandler(handler)
    return handlers


def _ping_worker_healthcheck() -> bool:
    """Ping the external monitor only after a successful worker DB poll."""
    url = os.getenv("WORKER_HEALTHCHECK_URL", "").strip()
    if not url:
        return True
    try:
        response = requests.get(url, timeout=5)
        if response.status_code >= 300:
            log.warning("worker healthcheck ping failed (HTTP %s)", response.status_code)
            return False
        return True
    except requests.RequestException as exc:
        # Healthcheck URLs often contain a token; never log the URL or exception text.
        log.warning("worker healthcheck ping failed (%s)", type(exc).__name__)
        return False


def _db(method, table, params=None, body=None, prefer=None):
    root, secret = os.getenv("SUPABASE_URL", "").rstrip("/"), os.getenv("SUPABASE_SERVICE_KEY", "")
    if not root or not secret:
        raise RuntimeError("Supabase worker credentials are missing")
    headers = {"apikey": secret, "Authorization": f"Bearer {secret}", "Content-Type": "application/json"}
    if prefer:
        headers["Prefer"] = prefer
    response = request_with_retry(
        method, f"{root}/rest/v1/{table}", retry_safe=(method.upper() == "GET" or table == "bot_heartbeats"),
        params=params, json=body, headers=headers, timeout=15,
    )
    if response.status_code >= 300:
        raise RuntimeError(f"Supabase {table} request failed ({response.status_code})")
    return response.json() if response.content else None


def enabled_settings():
    rows = _db("GET", "bot_settings", {"select": "*"}) or []
    return [row for row in rows if row.get("enabled") or row.get("emergency_stop")]


def reconcile_disabled_open_positions():
    """Reconcile disabled users' persisted open trades once when the worker starts."""
    settings_rows = _db("GET", "bot_settings", {"select": "*"}) or []
    settings_by_user = {row["user_id"]: row for row in settings_rows}
    open_rows = _db("GET", "trades", {"status": "eq.open", "select": "user_id"}) or []
    orphaned_users = {row.get("user_id") for row in open_rows
                      if row.get("user_id") and row.get("user_id") not in settings_by_user}
    failures = [(user_id, "MissingSettings") for user_id in orphaned_users]
    for user_id in orphaned_users:
        log.critical("startup reconciliation skipped for %s (no bot settings row)", user_id)
    disabled_open_users = {
        row.get("user_id") for row in open_rows
        if row.get("user_id") in settings_by_user
        and not settings_by_user[row["user_id"]].get("enabled")
        and not settings_by_user[row["user_id"]].get("emergency_stop")
    }
    for user_id in disabled_open_users:
        try:
            # create_engine loads that user's open trade rows and reconciles them
            # against only that user's exchange before returning.
            create_engine_with_retry(settings_by_user[user_id])
        except Exception as exc:
            log.error("startup reconciliation failed for %s (%s)", user_id, type(exc).__name__)
            failures.append((user_id, type(exc).__name__))
    return failures


def heartbeat(user_id, status, halt_reason=None):
    from datetime import datetime, timezone
    _db("POST", "bot_heartbeats", body={"user_id": user_id, "status": status, "halt_reason": halt_reason,
                                         "last_seen": datetime.now(timezone.utc).isoformat()},
        prefer="resolution=merge-duplicates,return=minimal")


def _profile_chat_id(user_id):
    rows = _db("GET", "profiles", {"user_id": f"eq.{user_id}", "select": "telegram_chat_id"}) or []
    return rows[0].get("telegram_chat_id") if rows else None


def create_engine(settings):
    user_id = settings["user_id"]
    keys = _db("GET", "exchange_keys", {"id": f"eq.{settings['exchange_key_id']}", "user_id": f"eq.{user_id}", "select": "*"}) or []
    if not keys:
        raise ValueError("user has no configured exchange key")
    keyrow = keys[0]
    plan_rows = _db("GET", "profiles", {"user_id": f"eq.{user_id}", "select": "plan,telegram_chat_id"}) or []
    profile = plan_rows[0] if plan_rows else {"plan": "demo"}
    enforce_plan(profile["plan"], settings["mode"], keyrow["mode"],
                 confirm_live=settings["mode"] == "live")
    key = decrypt_secret(keyrow["encrypted_key"])
    secret = decrypt_secret(keyrow["encrypted_secret"])
    cfg = Config.from_user(settings, key, secret, exchange=keyrow["exchange"], plan=profile["plan"],
                           live_confirmed=settings["mode"] == "live")
    cfg.store = "supabase"
    cfg.data_dir = Path(os.getenv("DATA_DIR", "data")) / user_id
    store = SupabaseStore(cfg.data_dir, cfg.supabase_url or os.getenv("SUPABASE_URL", ""),
                          cfg.supabase_key or os.getenv("SUPABASE_SERVICE_KEY", ""), user_id)
    cfg.supabase_url, cfg.supabase_key, cfg.user_id = os.getenv("SUPABASE_URL", ""), os.getenv("SUPABASE_SERVICE_KEY", ""), user_id
    exchange = CcxtExchange(cfg)
    alerts = Alerts(os.getenv("TELEGRAM_BOT_TOKEN", ""), profile.get("telegram_chat_id") or "",
                    user_id=user_id, chat_id_provider=lambda: _profile_chat_id(user_id))
    engine = Engine(cfg, exchange, RuleScorer(), RiskManager(cfg), store, alerts)
    open_rows = _db("GET", "trades", {"user_id": f"eq.{user_id}", "status": "eq.open", "select": "*"}) or []
    engine.reconcile(open_rows)
    return engine


def _fingerprint(row):
    stable = {k: v for k, v in row.items() if k not in ("enabled", "emergency_stop")}
    return hashlib.sha256(json.dumps(stable, sort_keys=True, default=str).encode()).hexdigest()


def _is_exchange_network_error_type(error_type: str) -> bool:
    if error_type in {"ConnectionError", "Timeout", "TimeoutError", "NetworkError",
                      "ExchangeNotAvailable", "RequestTimeout", "DDoSProtection", "RateLimitExceeded"}:
        return True
    try:
        import ccxt
        error_cls = getattr(ccxt, error_type, None)
        return isinstance(error_cls, type) and issubclass(error_cls, ccxt.NetworkError)
    except (ImportError, AttributeError):
        return False


def _is_exchange_network_error(exc: Exception) -> bool:
    return (isinstance(exc, (requests.ConnectionError, requests.Timeout))
            or _is_exchange_network_error_type(type(exc).__name__))


def create_engine_with_retry(settings, attempts: int = 3):
    """Retry transient connection failures while building and reconciling one user's engine."""
    for attempt in range(max(1, attempts)):
        try:
            return create_engine(settings)
        except Exception as exc:
            if not _is_exchange_network_error(exc) or attempt + 1 >= attempts:
                raise
            delay = min(10.0, 0.5 * (2 ** attempt))
            time.sleep(random.uniform(delay * 0.8, delay * 1.2))
    raise RuntimeError("engine initialization retry loop exhausted")


def _notify_user_error(user_id: str, error_type: str) -> None:
    """Send a generic worker error only to the affected user's linked Telegram chat."""
    try:
        chat_id = _profile_chat_id(user_id)
        token = os.getenv("TELEGRAM_BOT_TOKEN", "")
        if not chat_id or not token:
            log.warning("worker error alert unavailable for user %s", user_id)
            return
        Alerts(token, str(chat_id), user_id=user_id).send(
            f"Kairos bot paused after a {error_type} error. Check your exchange connection and bot settings."
        )
    except Exception as exc:
        log.warning("worker error alert failed for user %s (%s)", user_id, type(exc).__name__)


async def _to_thread_complete(fn, *args):
    """Do not abandon a synchronous exchange/order call when its asyncio task is cancelled."""
    task = asyncio.create_task(asyncio.to_thread(fn, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        try:
            await task
        finally:
            raise


async def user_loop(user_id: str, stop_event=None, shutdown_event=None, engines=None):
    engine, fingerprint = None, None
    next_engine_step = 0.0
    engine_failures = 0
    stop_event = stop_event or asyncio.Event()
    shutdown_event = shutdown_event or asyncio.Event()
    last_alert_type, last_alert_at = None, 0.0
    last_engine_error_type = None

    async def rebuild_exchange(settings, current):
        nonlocal engine, fingerprint
        replacement = await _to_thread_complete(create_engine_with_retry, settings)
        engine = replacement
        fingerprint = current
        if engines is not None:
            engines[user_id] = engine
        log.info("exchange client rebuilt for user %s after network errors", user_id)

    while not stop_event.is_set() and not shutdown_event.is_set():
        engine_step_failed = False
        try:
            rows = await _to_thread_complete(
                _db, "GET", "bot_settings", {"user_id": f"eq.{user_id}", "select": "*"}
            ) or []
            if not rows:
                await _to_thread_complete(heartbeat, user_id, "offline")
                return
            settings = rows[0]
            if not settings.get("enabled") and not settings.get("emergency_stop"):
                await _to_thread_complete(heartbeat, user_id, "offline")
                return
            current = _fingerprint(settings)
            if engine is None or (current != fingerprint and settings.get("enabled")):
                engine = await _to_thread_complete(create_engine_with_retry, settings)
                fingerprint = current
                next_engine_step = 0.0
                engine_failures = 0
                if engines is not None:
                    engines[user_id] = engine
            if settings.get("emergency_stop"):
                if engine and engine.halt_reason != "emergency stop":
                    await _to_thread_complete(engine.request_stop_accepting_entries)
                    await _to_thread_complete(engine._halt, "emergency stop", True)
                await _to_thread_complete(heartbeat, user_id, "halted", "emergency stop")
                if not settings.get("enabled"):
                    return
                await asyncio.sleep(POLL_SECONDS)
                continue
            if not settings.get("enabled"):
                await _to_thread_complete(heartbeat, user_id, "offline")
                return
            if current != fingerprint:
                engine = await _to_thread_complete(create_engine_with_retry, settings)
                fingerprint = current
                next_engine_step = 0.0
                engine_failures = 0
                if engines is not None:
                    engines[user_id] = engine
            if stop_event.is_set() or shutdown_event.is_set():
                break
            now = time.monotonic()
            if now >= next_engine_step:
                cfg = getattr(engine, "cfg", None)
                loop_seconds = max(POLL_SECONDS, int(getattr(cfg, "loop_seconds", 30)))
                next_engine_step = now + loop_seconds
                try:
                    await _to_thread_complete(engine.step)
                except Exception:
                    engine_step_failed = True
                    engine_failures += 1
                    backoff = min(ENGINE_RETRY_MAX_SECONDS,
                                  max(POLL_SECONDS, POLL_SECONDS * (2 ** min(engine_failures - 1, 10))))
                    next_engine_step = time.monotonic() + random.uniform(backoff * 0.8, backoff * 1.2)
                    raise
                exchange_error_count = int(getattr(engine, "_exchange_error_count", 0) or 0)
                exchange_error_type = getattr(engine, "_exchange_error_type", None)
                if (exchange_error_count >= EXCHANGE_RECONNECT_AFTER
                        and _is_exchange_network_error_type(str(exchange_error_type))):
                    engine_failures = max(engine_failures + 1, exchange_error_count)
                    last_engine_error_type = str(exchange_error_type)
                    backoff = min(ENGINE_RETRY_MAX_SECONDS,
                                  max(POLL_SECONDS, POLL_SECONDS * (2 ** min(engine_failures - 1, 10))))
                    next_engine_step = time.monotonic() + random.uniform(backoff * 0.8, backoff * 1.2)
                    if last_engine_error_type != last_alert_type or time.monotonic() - last_alert_at >= 900:
                        await _to_thread_complete(_notify_user_error, user_id, last_engine_error_type)
                        last_alert_type, last_alert_at = last_engine_error_type, time.monotonic()
                    if engine_failures >= EXCHANGE_RECONNECT_AFTER:
                        try:
                            await rebuild_exchange(settings, current)
                        except Exception as reconnect_error:
                            log.warning("exchange client rebuild failed for user %s (%s)",
                                        user_id, type(reconnect_error).__name__)
                else:
                    engine_failures = 0
                    last_engine_error_type = None
                    last_alert_type = None
            status = "error" if last_engine_error_type else "online"
            await _to_thread_complete(heartbeat, user_id, status,
                                      last_engine_error_type or engine.halt_reason)
        except asyncio.CancelledError:
            if engine:
                await _to_thread_complete(engine.request_stop_accepting_entries)
                await _to_thread_complete(engine._save_state)
            raise
        except Exception as exc:
            # Keep this user's failure inside their task; the manager continues servicing peers.
            error_type = type(exc).__name__
            last_engine_error_type = error_type
            log.error("user worker failed for %s (%s)", user_id, error_type)
            try:
                await _to_thread_complete(heartbeat, user_id, "error", error_type)
            except Exception:
                pass
            if error_type != last_alert_type or time.monotonic() - last_alert_at >= 900:
                await _to_thread_complete(_notify_user_error, user_id, error_type)
                last_alert_type, last_alert_at = error_type, time.monotonic()
            if (engine and engine_step_failed and _is_exchange_network_error(exc)
                    and engine_failures >= EXCHANGE_RECONNECT_AFTER):
                try:
                    # Rebuild the CCXT client and reconcile persisted positions before retrying.
                    await rebuild_exchange(settings, current)
                except Exception as reconnect_error:
                    log.warning("exchange client rebuild failed for user %s (%s)",
                                user_id, type(reconnect_error).__name__)
        if not stop_event.is_set() and not shutdown_event.is_set():
            await asyncio.sleep(POLL_SECONDS)
    if engine:
        await _to_thread_complete(engine.request_stop_accepting_entries)
        await _to_thread_complete(engine._save_state)


async def run_manager(shutdown_event=None):
    owns_shutdown_event = shutdown_event is None
    shutdown_event = shutdown_event or asyncio.Event()
    loop = asyncio.get_running_loop()
    installed_handlers = []
    if owns_shutdown_event:
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                loop.add_signal_handler(sig, shutdown_event.set)
                installed_handlers.append(sig)
            except (NotImplementedError, RuntimeError, ValueError):
                # Windows' asyncio loop does not support add_signal_handler.
                try:
                    signal.signal(sig, lambda *_args: loop.call_soon_threadsafe(shutdown_event.set))
                    installed_handlers.append(sig)
                except (ValueError, OSError):
                    pass
    tasks: dict[str, asyncio.Task] = {}
    user_stops: dict[str, asyncio.Event] = {}
    engines: dict[str, Engine] = {}
    next_worker_healthcheck = 0.0
    next_startup_reconcile = 0.0
    startup_reconcile_alerts: dict[str, tuple[str, float]] = {}
    startup_reconciled = False
    try:
        while not shutdown_event.is_set():
            try:
                now = time.monotonic()
                if not startup_reconciled and now >= next_startup_reconcile:
                    try:
                        failures = await _to_thread_complete(reconcile_disabled_open_positions)
                        startup_reconciled = not failures
                        for failed_user, error_type in failures:
                            previous = startup_reconcile_alerts.get(failed_user)
                            if (not previous or previous[0] != error_type
                                    or now - previous[1] >= 900):
                                await _to_thread_complete(_notify_user_error, failed_user, error_type)
                                startup_reconcile_alerts[failed_user] = (error_type, time.monotonic())
                    except Exception as exc:
                        if isinstance(exc, RuntimeError):
                            log.error("startup reconciliation scan failed (%s: %s)",
                                      type(exc).__name__, str(exc))
                        else:
                            log.error("startup reconciliation scan failed (%s)", type(exc).__name__)
                    next_startup_reconcile = time.monotonic() + 60
                settings_rows = await _to_thread_complete(enabled_settings)
                now = time.monotonic()
                if now >= next_worker_healthcheck:
                    await _to_thread_complete(_ping_worker_healthcheck)
                    next_worker_healthcheck = now + WORKER_HEALTHCHECK_INTERVAL
                settings_by_user = {row["user_id"]: row for row in settings_rows}
                active = set(settings_by_user)
                for user_id in active:
                    task = tasks.get(user_id)
                    row = settings_by_user[user_id]
                    # Emergency-stop-only rows run once to halt positions, then stay done.
                    should_restart = task is not None and task.done() and row.get("enabled")
                    if task is None or should_restart:
                        stop = asyncio.Event()
                        user_stops[user_id] = stop
                        tasks[user_id] = asyncio.create_task(
                            user_loop(user_id, stop, shutdown_event, engines),
                            name=f"kairos-{user_id}",
                        )

                for user_id in set(tasks) - active:
                    task = tasks[user_id]
                    if not task.done():
                        if not user_stops[user_id].is_set():
                            try:
                                await _to_thread_complete(heartbeat, user_id, "offline")
                            except Exception:
                                pass
                            user_stops[user_id].set()
                            engine = engines.get(user_id)
                            if engine:
                                await _to_thread_complete(engine.request_stop_accepting_entries)
                    elif not settings_by_user.get(user_id, {}).get("emergency_stop"):
                        tasks.pop(user_id, None)
                        user_stops.pop(user_id, None)
                        engines.pop(user_id, None)
            except Exception as exc:
                log.error("manager poll failed (%s)", type(exc).__name__)
            if not shutdown_event.is_set():
                await asyncio.sleep(POLL_SECONDS)
    finally:
        shutdown_event.set()
        for stop in user_stops.values():
            stop.set()
        # This waits for any in-flight buy/protection critical section, then prevents later buys.
        await asyncio.gather(*(
            _to_thread_complete(engine.request_stop_accepting_entries)
            for engine in list(engines.values())
        ), return_exceptions=True)
        await asyncio.gather(*tasks.values(), return_exceptions=True)
        for sig in installed_handlers:
            try:
                loop.remove_signal_handler(sig)
            except (NotImplementedError, RuntimeError, ValueError):
                pass


if __name__ == "__main__":
    configure_worker_logging()
    try:
        asyncio.run(run_manager())
    except KeyboardInterrupt:
        pass
