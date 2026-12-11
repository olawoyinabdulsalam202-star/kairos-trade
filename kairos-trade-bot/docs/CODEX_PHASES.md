# Prompts for the next phases (paste into Codex one at a time)

Always start with: "Read docs/AGENTS.md, docs/PHASES.md, and docs/README.md first, then do the task below. Run `python -m pytest -q` from `backend/` when done."

## Phase 2: Safety and multi-user backend
> Build a FastAPI backend in `backend/api/` for Kairos Trade. Use Supabase Auth (JWT) to identify users. Create tables
> (SQL migration files in `backend/supabase/migrations/`): `profiles` (user_id, plan: demo|pro|elite), `exchange_keys`
> (user_id, exchange, mode, encrypted_key, encrypted_secret, last4), `bot_settings` (user_id, symbols, stop_loss_pct,
> take_profit_pct, risk_per_trade_pct, max_open_trades, daily_loss_limit, min_score, mode, enabled). Enable RLS so users
> only access their own rows. Endpoints: save/delete exchange key (encrypt with AES-256-GCM using MASTER_KEY from env,
> verify with ccxt that the key has no withdrawal permission, store only last4 for display), get/update settings,
> start/stop bot, emergency stop, list trades. Enforce on the server: users on the demo plan can only use
> mode=demo and demo keys. Add tests for encryption, plan enforcement and RLS-related logic.

## Phase 2b: Exchange-side protection and reconciliation
> In `backend/bot/exchange.py`, place exchange-side protective orders (OCO on Binance spot, conditional orders on Bybit) right
> after each entry, cancel them when the bot closes a position itself, and on startup reconcile `state.json` and
> the Supabase `trades` table against real open orders and balances. If a position exists on the exchange without a
> stop, place one or close it. Add tests with a fake ccxt exchange.

## Phase 3: Bot manager for many users
> Create a worker (`backend/worker/manager.py`) that loads every enabled `bot_settings` row, decrypts that user's keys in memory
> only, and runs one `Engine` per user with asyncio, isolated so one user's error cannot affect others. Listen for
> settings changes and the emergency-stop flag (poll or Supabase Realtime). Heartbeat table so the dashboard can show
> "bot online". Graceful shutdown. backend/Dockerfile and docker-compose for a small VPS.

## Phase 4: Dashboard (React + Vite + Tailwind)
> Build the dashboard from the existing design: dark theme (#0B0E11 background, #161A1E panels, green #0ECB81 for profit
> only, red #F6465D for loss only), logo files in `assets/`. Pages: landing, sign in / sign up with Google (Supabase Auth),
> choose plan, dashboard (balance, today's P/L, bot on/off, emergency stop, TradingView Lightweight Charts with trade
> markers, open trades, history, stats, activity log), settings (API key entry that never shows the key again,
> stop-loss, take-profit, daily limit, Demo/Live switch locked for the Demo plan). Use Supabase Realtime for live trades.
> Mobile first. Include a risk disclaimer and never show invented profit numbers.

## Phase 5: Better scoring and backtesting
> Add a backtester (`backtest/`) that replays historical candles from the exchange through `Engine` with fees and slippage,
> reports win rate, expectancy, max drawdown and Sharpe, and supports walk-forward (train/test split) evaluation.
> Then add `MLScorer` (LightGBM on features from `backend/bot/indicators.py`) behind the same `score(symbol, df)` interface,
> trained on historical data with out-of-sample validation. Only enable it if it beats `RuleScorer` out of sample after fees.

## Phase 6: Payments and launch
> Add Paystack (and optionally Flutterwave) subscriptions for Pro and Elite, webhooks that update `profiles.plan`,
> plan checks on the server, and a billing page. Add Sentry, uptime checks, backups, a terms and risk disclosure page.
> Before accepting real users or real-money trading, get legal advice on regulation in Nigeria.
