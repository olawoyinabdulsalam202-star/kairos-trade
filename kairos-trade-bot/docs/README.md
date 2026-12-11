# Kairos Trade bot

A crypto trading bot. The standalone Phase 1 CLI is demo-only. The multi-user backend can route
eligible Pro/Elite accounts to live spot endpoints only when the server `ALLOW_LIVE` flag is enabled
and the user explicitly confirms live mode. Live mode remains disabled by default.

It scores each signal (0 to 100), opens a long trade only above your minimum score, sets a stop-loss and
take-profit on every trade, and stops itself when your daily loss limit is hit.

## Quick start

```bash
python -m venv .venv && source .venv/bin/activate      # Windows: .venv\Scripts\activate
python -m pip install -r backend/requirements.txt
cd backend
python -m pytest -q                         # all tests should pass (run from backend/)
python run.py sim --steps 1500              # offline simulation, no keys needed
```

## Run on a demo account

1. Get demo API keys
   - **Binance:** spot testnet at testnet.binance.vision (separate keys from your real account). Use `EXCHANGE=binance`.
   - **Bybit:** switch to Demo Trading in your account, then create API keys there. Use `EXCHANGE=bybit`.
   - Give the keys **trading permission only**. Never enable withdrawal.
2. On a fresh setup only, copy `backend/.env.example` to the project-root `.env` and fill in
   `API_KEY`, `API_SECRET`, and `MODE=demo`. Keep the existing root `.env` if it already contains
   your configuration.
3. Run CLI commands from `backend/`: `python run.py check` confirms the keys, prices and balance.
4. Run `python run.py demo` to start the bot. Logs go to `backend/data/bot.log`.

To test the order and Telegram paths without waiting for a strategy signal, run `python run.py demo --test-trade` from `backend/`. It places a demo market buy capped at 10 quote units, then immediately
places a market sell and continues normal strategy operation. Use this only with `MODE=demo` and demo keys.

For local single-user Telegram alerts, set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` in `.env`. For the
multi-user API, configure the shared `TELEGRAM_BOT_TOKEN`, `TELEGRAM_BOT_USERNAME`, and
`TELEGRAM_WEBHOOK_SECRET` on the server. Register `/telegram/webhook` with Telegram's `setWebhook` and use
the same webhook secret as its `secret_token` (Telegram sends it in the
`X-Telegram-Bot-Api-Secret-Token` header). Authenticated users call `/telegram/connect`, then open the returned
link; each user's alerts go to their linked chat. The bot token is never returned or logged.
Telegram must be able to reach the API over public HTTPS; `127.0.0.1` and other private/local URLs
cannot receive Telegram webhooks. The dashboard checks `GET /telegram/status` and reports the last
webhook HTTP error without exposing the registered URL or bot token. An HTTP 530 means the public
webhook host or its upstream service is failing; restore that API deployment before linking chats.
For a temporary local test, start the API and `cloudflared tunnel --url http://localhost:8000`, then
register the exact `trycloudflare.com` origin printed by cloudflared from `backend/`:
`python -m api.telegram_webhook_setup https://your-random-name.trycloudflare.com`. The command reads
the bot token and webhook secret from the root `.env`, does not print them, and preserves queued
updates. A quick tunnel URL changes when restarted, so register it again each time. Once delivery
works, generate a fresh Connect link because account-link codes expire after ten minutes.

## Your controls (.env)

| Setting | Meaning |
|---|---|
| `STOP_LOSS_PCT` | Close a trade if it falls this % from entry |
| `TAKE_PROFIT_PCT` | Close a trade if it rises this % from entry |
| `RISK_PER_TRADE_PCT` | % of equity risked if the stop-loss is hit (sets position size) |
| `MAX_POSITION_PCT` | Largest single position as % of equity |
| `MAX_OPEN_TRADES` | How many trades at once |
| `DAILY_LOSS_LIMIT` | In USDT. Reaching it closes everything and halts until the next UTC day |
| `MIN_SCORE` | Only trade signals at or above this score |

**Emergency stop:** create an empty file named `STOP` inside `backend/data/`. The bot closes all trades and stays off.
Delete the file to resume.

## IMPORTANT limits of Phase 1

- **Stops are checked by the bot, not by the exchange.** If the bot, your internet or the server is down, open
  trades are NOT protected. Phase 2 must add exchange-side stop orders (OCO).
- Long-only spot trading. No shorting or forex yet.
- The scoring is simple rules (`backend/bot/strategy.py`). It has no proven edge. Run it on demo for weeks and read
  `backend/data/trades.jsonl` and `backend/data/decisions.jsonl` before trusting any number.
- `python run.py sim` (from `backend/`) uses random synthetic prices. It proves the code works, not that the strategy makes money.
- After a crash the bot reloads open positions from `backend/data/state.json` but does not yet reconcile them with the
  exchange. Check your demo account after a restart.
- The Supabase store (`STORE=supabase`) is written but untested against a live project. Run
  `backend/supabase_schema.sql` first.

## Layout

```
backend/                 Python API, bot, worker, tests, schema, and runtime data
frontend/                React/Vite/Tailwind dashboard
assets/                  Kairos logos and brand files
docs/                    AGENTS.md, PHASES.md, README.md, CODEX_PHASES.md
docker-compose.yml       root-level API/worker orchestration
.env                     shared local configuration (never commit)
```

## Multi-user API and worker

The backend stores account settings in Supabase. Apply `backend/supabase_schema.sql` first if the existing `trades`
table has not been created, then apply `backend/supabase/migrations/202611120001_multi_user.sql` in the Supabase SQL editor.
The migration enables row-level security on profiles, exchange keys, settings,
heartbeats, Telegram connection codes, and trades. The API verifies Supabase access tokens and uses the
service role only on the server.

On a fresh install, copy `backend/.env.example` to the project-root `.env`. Set `MASTER_KEY` to a base64 encoded random 32-byte key, and configure
`SUPABASE_URL`, `SUPABASE_SERVICE_KEY`, and `TELEGRAM_BOT_TOKEN`. Keep `ALLOW_LIVE=false`. `MASTER_KEY`,
the service role key, and the Telegram token must never be exposed to a client. The service role key bypasses
RLS and must be treated as a server secret.

From `backend/`, run the API with `uvicorn api.app:app --reload` and the worker with `python -m worker.manager`. The API
requires a Supabase JWT in the Authorization bearer header. From the project root, run `docker compose up --build` on a small VPS. It provides `/exchange-keys`, `/settings`,
`/bot/start`, `/bot/stop`, `/bot/emergency-stop`, `/trades`, `/status`, `/telegram/connect`, and
`/telegram/webhook`, plus `DELETE /telegram` to disconnect.
Persist `/app/data` for per-user recovery state.

All exchange credentials are encrypted with AES-256-GCM and fresh random nonces. API responses expose only
the key's last four characters. Live mode requires a Pro or Elite profile, `ALLOW_LIVE=true`, and explicit
confirmation in the request; the exchange adapter rechecks these gates before selecting a production
endpoint. It remains off by default. On Bybit demo, the bot can place exchange-side stop and take-profit
triggers. For live Bybit spot, it places one exchange-side stop-loss; take-profit is monitored by the
worker and requires that process and its network connection to stay online. The Bybit API does not
offer OCO orders to API users, so live mode does not place two independent full-size sell triggers.
Binance currently uses bot-side stop monitoring; the worker warns that the process and network must
remain online. Do not treat bot-side monitoring as equivalent to exchange-side protection. Never enable
withdrawal permission on exchange keys. Run `python -m pytest -q` from `backend/` before deployment.

## Dashboard (Phase 4)

The React/Vite dashboard source is in `frontend/`. It reads the existing project-root `.env` for
`SUPABASE_URL`, `VITE_SUPABASE_ANON_KEY` (public anon/publishable key), and `VITE_API_BASE_URL`.
Never expose `SUPABASE_SERVICE_KEY` or `MASTER_KEY` to the browser. Run `npm install`, `npm test`, and
`npm run dev` from `frontend/`. Set the API server's `CORS_ORIGINS` to the exact frontend origins (never `*`).
The dashboard uses saved account and trade data only; see `../frontend/README.md` for current API coverage,
Realtime setup, and the missing wallet balance/candle data endpoints.

### Run the multi-user app locally

Open separate terminals from the project root and start each process from `backend/`:

```powershell
cd backend
python -m uvicorn api.app:app --host 127.0.0.1 --port 8000
```

```powershell
cd backend
python -m worker.manager
```

In a third terminal, start the dashboard from `frontend/` with `npm run dev`. The API saves the
user's enabled setting; the worker reads it and runs strategy cycles. Starting only the API and
frontend will not place trades. Keep the worker terminal open and check the dashboard for the
worker's online heartbeat. For local Telegram connects, set `TELEGRAM_MODE=polling` in the project-root
`.env` and run `python -m api.telegram_poll` from `backend/` in a fourth terminal alongside the API,
worker, and frontend. Polling removes the registered webhook while preserving pending updates; do not
run the polling process together with a registered webhook. Without polling, Telegram webhooks require
a publicly reachable HTTPS API deployment; a local API alone cannot receive callbacks from Telegram.
