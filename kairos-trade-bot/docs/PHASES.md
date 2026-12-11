# Kairos Trade — Master Phase Plan & Handoff for Codex

Read this file fully before writing any code. It tells you what Kairos Trade is, what is already
built and verified, what is still missing, and the order to build the rest in. Where this file and
docs/AGENTS.md disagree, docs/AGENTS.md's safety rules win.

**Start every session by checking status, not by assuming.** From `backend/`, run the test suite
(`python -m pytest -q`); then read `backend/bot/`, `backend/api/`, `backend/worker/` if present, and the latest entries under
"Project log" at the bottom of this file, before deciding which phase to resume. Update the
"Status" line of each phase and append to the Project log when you finish meaningful work, so the
next session (human or AI) can pick up correctly without re-reading the whole chat history.

## 0. What this product is

Kairos Trade is an automated trading bot (crypto first, forex later) with a web app around it.
Users sign up, choose a plan, connect their own exchange account, set their own risk limits, and
the bot trades for them, alerting them on Telegram. It is being built by one solo developer
(Abdul, Nigeria) with free-tier infrastructure, so every phase should stay as simple and cheap as
possible while still being safe.

## 1. The non-negotiable safety principles

These apply to every phase, every file, every refactor. **Treat protecting the user's money as a
higher priority than any feature, deadline, or convenience.**

1. **No bot can guarantee profit.** Never write, generate, or allow copy, UI text, logs, or test
   fixtures that promise profit or "safe gains." The honest promise is: small controlled losses,
   bigger wins on average, and no disasters — proven by logs, not claimed in marketing.
2. **Live trading is opt-in at every layer, never the default.** A fresh install, a fresh user, a
   fresh deploy must all start in `demo`/sandbox mode. Flipping to live requires an explicit flag
   AND a plan check AND (once users exist) explicit user confirmation.
3. **The Demo plan can never reach a real account.** This must be enforced server-side, not just
   hidden in the UI. Write a test that tries to defeat it from the API directly and confirm it
   fails.
4. **Every open position must have a stop-loss.** Prefer exchange-side stop orders (the exchange
   enforces it even if the bot, server, or internet goes down) over bot-side price checks alone.
   If only a bot-side check is available for a given exchange/market, say so loudly in logs and
   docs — don't silently treat it as equivalent.
5. **API keys are radioactive.** Never log them, print them, return them in any API response,
   commit them, or put them in test fixtures as real-looking values. Encrypt at rest
   (AES-256-GCM, server-held master key). Reject any key with withdrawal permission, verified
   against the exchange, not just trusted from user input.
6. **Daily loss limits and emergency stop must work even when other things break.** They are
   checked first in the loop, before trying to open new trades, and a failure elsewhere in the
   loop must not prevent them from firing.
7. **One user's bug must never touch another user's money.** In the multi-user worker, isolate
   failures per user. A crash, exception, or bad API response for user A must not stop, slow, or
   corrupt the bot for user B.
8. **Every change to risk logic, order placement, or anything touching real or demo money needs a
   test.** No exceptions. If you can't write a test for it, that's a sign to slow down and ask.
9. **Prefer boring and explicit over clever.** This is financial software for a first-time
   founder's real users eventually. Clear, readable, well-tested code beats a clever abstraction.
10. **When in doubt about a safety trade-off, stop and flag it** in your output instead of guessing
    silently. A clearly flagged unresolved risk is useful; a silently-assumed-safe shortcut is not.

## 2. Phase map and status

Update the status markers (`DONE`, `IN PROGRESS`, `NOT STARTED`) as work completes.

### Phase 1 — Single-user bot core — **DONE**
Local Python bot, no backend, no multi-user. Runs against a Bybit (or Binance testnet) demo
account from one machine via `.env`.
- `backend/bot/config.py` — settings + validation. Live mode blocked outright in this phase.
- `backend/bot/exchange.py` — ccxt adapter (Bybit demo / Binance testnet), offline paper exchange,
  synthetic data feed for simulation.
- `backend/bot/strategy.py` + `backend/bot/indicators.py` — rule-based scorer (EMA, RSI, ATR, momentum,
  breakout, volume). Long-only, spot only.
- `backend/bot/risk.py` — stop-loss/take-profit levels, position sizing (risk % of equity), daily loss
  cap, max open trades.
- `backend/bot/engine.py` — main loop: manage exits → check daily cap → look for entries → persist
  state. Recovers open positions from `backend/data/state.json` after a restart.
- `backend/bot/alerts.py` — Telegram notifications (start, open, close).
- `backend/bot/store.py` — local JSONL files, or Supabase (write path exists but was not yet verified
  live against a real Supabase project at the time this phase closed).
- `backend/run.py` — `sim`, `check`, `demo`, `testtrade`, `why` commands.
- Verified live on a real Bybit demo account: connection, balance/price reads, order placement
  (a forced smoke-test buy+sell completed with real fees), Telegram alerts on start/open/close.
- **Verified 2026-12-03:** a real strategy-driven (non-forced) ETH/USDT entry opened and closed on
  Bybit demo with exchange-side stop-loss and take-profit visible. See Phase 2 Step 4 below.
- **Known limitation carried forward:** stop-loss/take-profit were bot-side checks only in this
  phase (fixed in Phase 2, Step 4 below).

### Phase 2 — Multi-user backend — **IN PROGRESS**
Turns the single-user `.env`-driven bot into a backend where every user's settings, keys, and
plan live in a database, with a real API in front of it.

- **Step 1 (Supabase schema: profiles, exchange_keys, bot_settings, bot_heartbeats, trades, RLS
  on every table) — DONE.**
- **Step 2 (FastAPI in `backend/api/`, Supabase JWT auth, exchange key save/delete with AES-256-GCM
  encryption + ccxt-verified withdrawal-permission rejection, settings CRUD, bot start/stop/
  emergency-stop, server-side plan enforcement blocking Demo-plan users from live mode) — DONE.**
  Entry point is `backend/api/app.py`.
- **Step 3 (Telegram connect: one shared bot, one-time linking code, webhook saves chat_id,
  disconnect) — DONE.** The expired-code rejection path is covered with a fixed clock in
  `backend/tests/test_telegram_connect.py`; it rejects an expired code without claiming it or writing a profile.
- **Step 4 (exchange-side stop-loss/take-profit orders on Bybit demo, placed right after entry
  and cancelled on bot-side close; startup reconciliation of `state.json` + the `trades` table
  against real exchange balances/open orders) — DONE.** Reconciliation now persists exchange-side
  exits so restart cannot resurrect them. On 2026-12-03 the user ran
  From `backend/`, the user ran `python run.py verify-strategy --minutes 60`: the configured strategy opened ETH/USDT
  (8.27099 units at 1658.36), confirmed exchange stop-loss 1633.4846 and take-profit 1708.1108
  were visible, then closed only that verification position at 1654.56. Reported PnL was
  -58.8309 USDT (-0.43%). This verifies the order plumbing only; it is not evidence of a strategy
  edge. BTC and ETH balances not tracked as bot positions were warned about and left untouched.
- **Step 5 (backend/worker/manager.py: one isolated bot engine per enabled user with asyncio, heartbeats,
  settings/emergency-stop polling, backend/Dockerfile + docker-compose) — DONE (implementation and unit
  tests).** Worker failures are contained per user and sent only to that user's linked Telegram
  chat. Shutdown stops new entries, waits for an in-flight entry/protection sequence, persists
  state, and leaves open positions protected rather than force-closing them. Tests cover broken-key
  isolation, per-user alert routing, emergency-stop scope, disabled users, in-flight work, and the
  engine entry gate. The user reports that the worker has been operated with multiple test users;
  this shell could not independently verify Supabase because outbound requests fail through its
  proxy.
- **Step 6 (guarded live spot execution for Pro/Elite through the multi-user worker) - DONE
  (implementation and fake-client tests; no live orders sent).** The adapter routes `demo` through
  the exchange's demo/sandbox endpoint and routes `live` through production only after the
  exchange-boundary check confirms the server `ALLOW_LIVE` flag, Pro/Elite plan, and explicit
  confirmation. API plan enforcement also requires a matching live key and confirmation at save
  and start. Standalone CLI config remains non-live by default. Demo mode can place exchange-side
  stop/take orders. Live Bybit spot places one exchange-side stop-loss and keeps take-profit
  bot-managed: Bybit's API/help documentation says OCO is unavailable to API users, so two
  independent full-size sell triggers are unsafe. Other markets without exchange conditional
  protection send a prominent bot-side-only warning. Live endpoint selection is unit-tested, but
  real live account/order behavior has deliberately not been exercised by Codex.

Codex prompt for Step 5 (use once Step 4 is confirmed working live):
```
Read `docs/AGENTS.md`, `docs/PHASES.md` sections 1 and 2, and the existing `backend/api/` and `backend/bot/` code before starting. Run from `backend/`.
Build `backend/worker/manager.py`: an asyncio process that loads every bot_settings row with enabled=true,
decrypts that user's exchange key in memory only (never written to disk or logged), and runs one
Engine instance per user concurrently. A crash or repeated error for one user must be caught,
logged, alerted to that user only, and must not affect any other user's loop. Poll bot_settings
and the emergency_stop flag every few seconds (or use Supabase Realtime if already wired) so a
user's change takes effect within that window without restarting the whole worker. Write to
bot_heartbeats on every loop per user so the dashboard can later show "bot online" / "last seen".
Graceful shutdown on SIGTERM: stop accepting new entries, let in-flight order calls finish, do not
force-close open positions on shutdown. Add `backend/Dockerfile` and root `docker-compose.yml` suitable for a
small VPS. Write tests that specifically prove: (a) a user with a broken/invalid key does not
stop other users' loops, (b) emergency_stop for one user does not affect others, (c) a disabled
user's loop actually stops. Run `python -m pytest -q` from `backend/`. Report what you built, what you could not
test (e.g. anything needing a real multi-hour run), and any risk you see.
```

### Phase 3 - Hardening the worker in production - **DONE (implementation and unit tests)**
The user reports the Phase 2 worker has been exercised with multiple test users. This shell could
not independently verify Supabase because its proxy blocks outbound access.
- **Reconnect/backoff:** bounded retries for Supabase reads, heartbeat upserts, and idempotent trade
  upserts; per-user exponential backoff after engine errors; rebuild and re-reconcile the CCXT
  client after repeated network failures.
- **Worker-level heartbeat:** optional `WORKER_HEALTHCHECK_URL` ping after successful Supabase
  polling; a missing ping lets the external monitor detect a dead worker. It is separate from
  per-user heartbeats and never logs the tokenized URL.
- **Structured logs:** JSON lines to stdout plus a rotating worker log file (5 MB, three backups).
- **Restart procedure:** `backend/worker/OPERATIONS.md` documents graceful container stop/start and
  verification. Startup reconciles active users when their loops are created and also reconciles
  disabled users with persisted open trades. Tests cover per-user isolation and transient retries.

### Phase 4 — Real frontend (React + Vite + Tailwind) — **IN PROGRESS**
Build the actual app from the published mockup and the Kairos Trade logo, wired to the real
Phase 2 API instead of fake local state.
- Pages: landing (Abdul is replacing this one himself — don't rebuild it unless asked), sign
  in/sign up with Supabase Auth incl. Google, plan chooser, dashboard, settings.
- Dashboard must read real data via the API (and Supabase Realtime for live trade updates), not
  mock data. No invented/sample profit numbers presented as if real.
- Settings: exchange key entry that **never** redisplays the full key after saving (masked, e.g.
  `abcd••••••••wxyz`), stop-loss/take-profit/daily-limit inputs bound to `bot_settings`, a
  Live/Demo toggle that is **disabled in the UI for Demo-plan users** (and still blocked
  server-side regardless, per Phase 2 Step 2 — the frontend lock is a UX nicety, not the real
  enforcement).
- Palette: background `#0B0E11`, panels `#161A1E`, borders `#2B3139`, text `#EAECEF`, muted
  `#848E9C`, profit green `#0ECB81` (profit meaning only), loss red `#F6465D` (loss meaning only),
  accent per the Kairos Trade logo (mint-green), Sora for headings.
- Mobile-first, since many users will check on phones.

**Design quality bar — this must NOT look like a generic AI-generated template.** A trading app
is asking people to trust it with money, so a cookie-cutter "purple gradient + glassmorphism +
default shadcn cards" look actively hurts trust, however functional the code is. Before writing
any component:
- Study how real trading platforms actually feel (Bybit, Binance, Revolut, Robinhood) — dense,
  confident, data-forward, not padded with empty decorative space or stock-photo hero sections.
- Derive spacing, type scale, and accent usage from the Kairos Trade logo and the existing mockup
  rather than inventing a new generic look. Reuse real content and real numbers in design review,
  not lorem-ipsum/placeholder text, so density and truncation are checked against reality.
- Avoid default-feeling tells: identical rounded-corner cards everywhere with no hierarchy,
  centered-everything layouts, overuse of soft drop shadows and gradients, generic emoji or
  stock icons where a precise one (candlestick, shield, clock) would say more, and filler
  micro-copy ("Unlock your trading potential!") instead of specific, confident, plain language.
- Every screen should read as *designed for this product* — e.g. the open-trades table should
  look like it was built by someone who trades, not like a generic admin dashboard template with
  "trading" words dropped in.
- If using a component library (shadcn/ui, etc.) as a base, restyle it deliberately — don't ship
  its defaults unchanged.

### Phase 5 — Backtesting and a real ML scorer — **NOT STARTED**
- `backtest/` replays historical candles through the real `Engine` (same code path as live, not a
  separate shortcut implementation) with realistic fees and slippage; reports win rate,
  expectancy, max drawdown, Sharpe; supports walk-forward (train/test split) evaluation to avoid
  overfitting.
- `MLScorer` (e.g. LightGBM on features derived from `backend/bot/indicators.py`) behind the *same*
  `score(symbol, df) -> Signal` interface as `RuleScorer`, so it's a drop-in swap.
- **Only ever enable the ML scorer in place of the rule scorer if it beats the rule scorer
  out-of-sample, after fees, in the walk-forward backtest.** Do not enable it on the strength of
  in-sample results alone — that's the classic overfitting trap for trading bots, and this
  project should not repeat it.

### Phase 6 — Payments, monitoring, legal readiness — **NOT STARTED**
- Paystack (and optionally Flutterwave) subscriptions for Pro/Elite, webhooks updating
  `profiles.plan`, billing page, server-side plan checks re-confirmed (don't just trust the
  webhook blindly for security-critical gating — reconcile against Paystack's own status
  periodically too).
- Sentry + uptime checks + backups.
- Terms of service and a clear risk disclosure page: trading can lose money, no profit is
  guaranteed, demo results don't guarantee live results.
- **Before accepting real users' money or real exchange keys in live mode, Abdul gets legal
  advice on Nigerian (and any other relevant jurisdiction's) regulation of automated trading /
  fund management.** Do not treat this as optional or skip it because the code is ready — the
  code being ready does not make it legal to operate.

## 3. Known open risks (carry these forward until resolved)

- Exchange-side protection and a strategy-driven open/close were observed on Bybit demo, but the
  user must continue monitoring demo positions; a single run does not establish reliability.
- Supabase trade persistence still needs confirmation against the live project. Unit tests do not
  verify the deployed schema, service-role permissions, or real multi-user data isolation.
- The exchange account had BTC/ETH balances not tracked by the bot. Reconciliation warns and leaves
  these balances untouched; verify/clean them manually in the demo account if desired.
- The rule-based strategy has no proven statistical edge. Treat all demo results so far as "the
  plumbing works," not "the strategy is profitable."

## 4. Project log

Append a short dated entry here whenever you finish meaningful work, so the next session knows
exactly where things stand without re-reading everything above.

- 2026-11-12: Phase 1 complete and verified live on Bybit demo (connection, balance, forced
  smoke-test trade, Telegram alerts). No real strategy-driven entry yet (market was in a
  long-only-unfriendly downtrend during testing).
- 2026-11-19: Phase 2 Steps 1–3 done (schema, FastAPI backend with encrypted keys + withdrawal
  rejection + plan enforcement, Telegram connect/disconnect). Step 3 expiry gap was closed by a
  fixed-clock test already present in `backend/tests/test_telegram_connect.py`.
- 2026-11-22: Phase 2 Step 4 code complete (exchange-side SL/TP + startup reconciliation), full
  test suite passing (70 passed, 2 skipped). Still needs a real live-demo end-to-end run before
  being marked fully done. (The following entry corrects the Step 5 status.)
- 2026-12-02: Rechecked source and tests. Step 5 has partial implementation and deployment files
  despite the old NOT STARTED marker; its safety behavior is not yet sufficiently tested. Found
  raw exchange exception text in four engine error logs, which could expose signed request
  details; changed those paths to log exception type only and added a regression test. The bare
  `python -m pytest -q` cannot collect inaccessible scratch directories. `python -m pytest -q tests`
  reports 71 passed and 2 skipped but errors on 8 `tmp_path` fixtures and temp-directory cleanup
  because of Windows sandbox permissions. Step 4 remains in progress pending a real Bybit demo
  run (exchange-visible stop-loss and strategy-driven open/close); worker Step 5 remains in
  progress and must wait for that gate.
- 2026-12-02 (follow-up): Fixed reconciliation to persist state after exchange-side exits, so
  closed positions are not resurrected on restart; added a regression test. Added workspace-local
  pytest temp fixtures and excluded inaccessible scratch folders so the exact `python -m pytest -q`
  command now completes: 85 passed, 2 skipped. A further scan found Supabase error logs could emit
  response or exception text; they now log status/type only, with a regression test. Added worker
  tests for invalid-key isolation,
  emergency-stop scope, and disabled-user exit; fixed disabled loops building engines and
  emergency-stop-only loops restarting forever. Bybit demo connection succeeded; existing saved
  stop orders were already closed and positions had exited, so reconciliation cleared stale local
  state. A subsequent 10 USDT smoke trade confirmed stop and take-profit triggers were visible on
  Bybit and closed cleanly. The normal strategy cycle had no signal. Step 4 remains in progress;
  Step 5 remains in progress with failure alerts and graceful shutdown still unimplemented.
- 2026-12-03: Continued live Bybit demo verification without changing the configured scorer or
  trend rule. A bounded strategy observation ran about 70 cycles; BTC and ETH remained blocked by
  `trend not confirmed` (scores reached 32 and 38). No strategy-driven position opened. A later
  exchange request stalled; after read-only checks showed zero saved positions and no open
  protective sell orders, the observer was stopped. The real strategy-driven open/close gate is
  still unverified, so Phase 2 Step 5 work remains gated. Final test run: 85 passed, 2 skipped.
- 2026-12-03 (verification tooling): Added `verify-strategy` to run the unchanged RuleScorer and
  Engine on Bybit demo for a bounded window. It rejects live mode and unsupported exchanges,
  refuses to start with an existing position, caps verification exposure at one position, checks
  exchange stop/take visibility, and closes only the position created during the check. No signal
  is forced; a timeout is reported as inconclusive. Added tests for live-mode rejection, timeout,
  protected entry/close, unprotected entry cleanup, and preserving pre-existing positions. Full
  suite: 91 passed, 2 skipped. The user's first run failed with a network error; system DNS
  returned NXDOMAIN for Bybit demo, while Cloudflare DNS resolved it. This shell's proxy points
  to 127.0.0.1:9 and direct HTTPS is unavailable here. Added a stage-specific DNS/VPN/proxy hint
  without exposing exception text. Saved local state contains zero positions; exchange open orders
  could not be rechecked while connectivity was unavailable.
- 2026-12-03 (demo gate and worker shutdown): The user completed the strategy-driven Bybit demo
  check: ETH/USDT opened under the configured scorer, exchange SL/TP were visible, and the check
  closed its own position. Marked Phase 2 Step 4 done; the close was a loss (-58.8309 USDT), which
  confirms execution only, not profitability. Finished Step 5 per-user error alerts and graceful
  shutdown. Shutdown serializes against an in-flight entry/protection sequence, blocks later buys,
  and waits for worker calls without force-closing positions. Added tests for shutdown/entry
  ordering, protection-before-persistence, and secret-free protection error logging. The initial
  full suite exposed an outdated emergency-stop test fake; fixed it. Final `python -m pytest -q`:
  97 passed, 2 skipped. Phase 3 remains gated on a real multi-user worker reliability run; live
  Supabase trade persistence also remains unverified.
- 2026-12-04 (worker cadence and operations gate): Found that worker settings polling also drove
  `Engine.step()`, causing engine cycles every 5 seconds instead of respecting the configured
  `loop_seconds` (normally 30). Separated the engine schedule from settings/emergency-stop polling;
  error retries now respect that schedule, and error heartbeats/alert cooldowns persist until a
  successful engine step. Added timing and repeat-error regression tests. Final
  `python -m pytest -q`: 99 passed, 2 skipped. Attempted a read-only aggregate query of
  `bot_settings` using local environment credentials; this shell could not reach Supabase because
  of a `ProxyError`, so no user counts or enabled modes could be verified. No worker was started
  and no database or exchange state was changed. The user reports multi-user worker operation;
  deployed Supabase trade persistence remains unverified.

- 2026-12-04 (live protection safety and phase review): Rechecked the production Bybit order flow and
  found it placed two independent full-size conditional sells. Bybit's official help/API docs say
  OCO is unavailable to API users, so simultaneous trigger/cancel timing could leave an extra sell
  capable of touching the account's remaining base balance. Changed live Bybit protection to one
  exchange-side stop-loss and bot-managed take-profit; demo retains the verified stop/take pair.
  Added tests for one-stop live protection and retained bot take-profit. Updated README and phase
  notes. The first full test run caught a legacy engine fixture without `cfg` and an outdated alert
  count assertion; fixed both. Final `python -m pytest -q`: 117 passed, 2 skipped in 51.91s.
  Phase 3 implementation and unit-test work is complete; deployed Supabase persistence and live
  order behavior remain external checks. Phase 4 frontend is next.

- 2026-12-05 (Phase 4 frontend foundation): Began the React/Vite/Tailwind dashboard in `frontend/` using the
  Kairos logo and the documented trading palette. No published mockup/zip was present in the
  project tree, so visual matching against that reference remains unverified. Added Supabase
  email/password and Google sign-in,
  authenticated API access, per-user profile/trade/heartbeat reads, Realtime subscriptions with a
  30-second polling fallback, overview/open-trade/history views, bot start/stop/emergency controls,
  settings and masked exchange-key management, Telegram linking, and a read-only plan page because
  billing is Phase 6. The chart plots cumulative realized PnL from actual closed trade rows; the API
  does not expose wallet balance or candles, and the UI does not invent them. Added API CORS with an
  exact-origin allowlist and a Supabase Realtime publication migration for trades/heartbeats. Focused
  checks: 5 Node metric assertions, 2 API CORS tests, and `python -m pytest -q` (119 passed,
  2 skipped). `node --check` passed for the API helper and metrics module. `npm install` is blocked because
  the configured proxy at 127.0.0.1:9 refuses connections; Vite is therefore unavailable, so no
  frontend production build or browser visual check could be run. Phase 4 remains in progress pending
  dependency installation, build/browser verification, and the user's Supabase environment config.

- 2026-12-05 (frontend layout and environment consolidation): Moved the React app from `web/` to
  `frontend/` beside the Python backend, removed its separate env template, and configured Vite to
  read the project-root `.env`. Only the API URL, Supabase URL, and public anon key are defined for
  browser code; a regression test injects a server-key sentinel and confirms it cannot enter those
  definitions. Reused the existing Supabase URL and set the local API URL in `.env`; the existing
  env has only `SUPABASE_SERVICE_KEY`, not the public anon key, so that server secret was not copied
  to the browser. The empty root npm lockfile was removed and paths/docs/ignore rules now point to
  `frontend/`. `npm test` passes (5 metric assertions plus 3 environment safety checks),
  `npm run build` succeeds, the built files were scanned without finding the service key, and
  `python -m pytest -q` passes (119 passed, 2 skipped). Phase 4 remains in progress until the public
  anon key is configured and the authenticated UI is checked in a browser. Windows still holds the
  now-empty old `web/` directory open, so its final directory removal is pending; valuable bot
  backup and runtime data folders were preserved.

- 2026-12-05 (monorepo reorganization): Captured the pre-move tree before edits (full listing in the
  sibling `pre-reorg-tree.txt`). Baseline tests: 119 passed, 2 skipped. Moved Python packages, tests,
  requirements, pytest config, migrations/schema, runtime data, Dockerfile, and the maintenance
  script into `backend/`; moved the four project documents into `docs/`; kept `frontend/` and
  `assets/` at the project root. Runtime `data/` was moved intact to `backend/data/`. Kept the real
  root `.env` as the sole local config source, added `backend/.env.example` with a clearly separated
  browser-public section, and made Vite derive its public Supabase URL from `SUPABASE_URL`; no
  service key is exposed. Updated Docker Compose build contexts, docs, and ignore rules without
  changing trading logic or API behavior. Deleted only bytecode/Vite/build caches and the explicitly
  requested obsolete `bot_backup/` snapshot (some files matched current code; engine/exchange/store
  were older copies). After-move tests: 119 passed, 2 skipped. Frontend metric/env tests passed, Vite
  build succeeded, dev server returned HTTP 200, and Compose YAML parsed with both services using
  `./backend`. Docker itself is unavailable here, so an actual container build was not run. Several
  named pytest/scratch folders remain inaccessible to this shell, and Windows still locks the empty
  old `web/` directory; they were not forcibly removed. `tests/_fixture_temp/` remains because the
  pytest fixture requires it. `frontend/node_modules/` remains as the installed app dependencies.

- 2026-12-05 (cleanup retry after process shutdown): Removed the empty obsolete `web/` directory.
  Retried deletion of the remaining named pytest/scratch folders after the user stopped processes; the
  filesystem rejected each with `UnauthorizedAccessException`, so they remain untouched. Their paths
  are recorded in the handoff/tree listing; no ACL changes or forced permission workarounds were made.

- 2026-12-05 (settings, Telegram, and worker troubleshooting): Confirmed the multi-user settings,
  API, and worker code exists; the dashboard Start action only enables a saved settings row and
  requires the separate worker process to execute trades. Found the frontend showed the same
  “Saved” label after saving a key even though settings might still be unsaved, and newly saved
  demo keys were not selected for bot settings. Separated key/settings feedback and select a saved
  key of the active mode, with an explicit instruction to save settings afterward. Added
  authenticated `/telegram/status`, which reports webhook health without returning its URL or
  token, and show worker-offline and Telegram delivery diagnostics in the dashboard. A read-only
  Telegram check found the configured username matches the bot and the public HTTPS webhook route
  is registered, but Telegram reports HTTP 530 with pending updates; the public host/origin must be
  repaired outside this codebase. Documented local API, worker, and frontend startup separately.
  Added regression coverage for settings save/start and secret-safe webhook diagnostics. Final
  `python -m pytest -q`: 121 passed, 2 skipped. Frontend `npm test` passes (5 dashboard metric and
  3 environment safety checks), and `npm run build` succeeds (Vite reports one chunk above 500 kB).
  Deployed worker operation and Telegram callback recovery remain external checks.
  Security follow-up: rotate the Supabase service-role key and Telegram bot token/webhook secret;
  no credential values are recorded here. Their updated values must be applied to local and hosted
  server environments, then Telegram's webhook must be registered again with the matching secret.

- 2026-12-06 (settings persistence verification): Traced the exact `/bot/start` message to a
  settings row with no selected key. Found `PUT /settings` returned the request body as a
  successful response when Supabase returned no representation and an owner-scoped readback found
  no row, which could make the UI claim a save that Start could not see. Changed settings PUT/PATCH
  and bot state changes to verify the persisted row and submitted values before reporting success;
  missing/stale writes now fail with a safe 502. Added tests for missing and stale readbacks and a
  settings-save-to-demo-start flow. Rechecked Telegram read-only: webhook is registered but still
  gets HTTP 530, now with three pending updates. This is a public webhook-host/upstream failure;
  the legacy CLI uses a separate single-user `.env` flow and does not run the dashboard's
  multi-user worker. Final `python -m pytest -q`: 123 passed, 2 skipped. Frontend `npm test` passes
  (5 dashboard metric and 3 environment safety checks), and `npm run build` succeeds with the
  existing chunk-size advisory. The user must restart the API process to load this fix; worker and
  webhook deployment still need external verification.

- 2026-12-06 (worker Supabase connection): The user's worker repeatedly logged startup
  reconciliation `RuntimeError`s. Found the inherited HTTP proxy prevented Supabase access in this
  shell: a normal worker request failed, while the same read-only Supabase query made directly
  succeeded. Added `api.network.add_host_to_no_proxy`, which adds only the exact configured
  Supabase hostname to both proxy-exclusion variables while preserving all other proxy settings.
  Applied it in API and worker startup. Read-only worker and API Supabase queries both returned
  successfully after the change; no trade or reconciliation was started. Added a unit test for
  preserving other proxy settings. `python -m pytest -q`: 124 passed, 2 skipped. Restart both API
  and worker processes to load the fix; live/demo account execution was not exercised.

- 2026-12-06 (temporary Telegram tunnel registration): The dashboard still reported webhook HTTP
  530 and queued updates after the user started Cloudflare Tunnel. Clarified that opening a tunnel
  does not update Telegram's registered webhook. Added `python -m api.telegram_webhook_setup` to
  register the current public HTTPS origin using server-side `.env` credentials, with no credential
  output and `drop_pending_updates=false`. It validates the origin and secret format. Documented
  the command and ten-minute link-code expiry. The actual webhook registration was not run because
  the user's temporary tunnel URL is only available in their cloudflared terminal. Telegram tests
  pass; full suite: 129 passed, 2 skipped.

- 2026-12-10 (local Telegram polling and settings diagnostics): Verified the settings form keeps
  unsaved edits across identical settings refreshes, the exchange-key save notice is under its
  form, key-selection guidance reflects whether the key is attached, and polling mode hides the
  webhook warning. Added class-only, secret-safe exchange-key validation hints and a polling-mode
  Telegram status response that avoids a webhook API request. Added `api.telegram_poll` for local
  Telegram connect: it preserves pending updates while removing the webhook, polls message updates
  with ordered offsets, retries each failing update up to five times, and avoids logging token URLs
  or exception text. Documented its four-terminal local setup. Worker reconciliation errors now
  include safe RuntimeError details while keeping other exception types class-only. Added tests for
  polling order/offset/retry/replies, polling status, and safe key-error hints. Backend suite:
  139 passed; frontend tests: 8 checks passed; Vite production build succeeded with the existing
  large-chunk advisory. No Telegram polling process, webhook, worker, or trading process was started;
  a real local Telegram connect remains to be verified by the user.

- 2026-12-11 (dashboard market price chart): Added authenticated `GET /market/candles` using a
  lazy public Bybit/Binance CCXT client and a lock-protected 10-second cache keyed by symbol,
  timeframe, and limit. The response includes the current forming candle; exchange failures return
  a generic 502 and log only the exception class. Added a dashboard SVG candlestick panel with
  15-second visible-tab refresh, saved-market selection, trade entry/exit markers, and pure tested
  layout/marker helpers. The uploaded `Trading_Bot_Demo.html` was not present in the accessible
  project tree, so the implementation follows the requested chart description and existing panel
  styling. The baseline had one unrelated Telegram status test depending on the local
  `TELEGRAM_MODE`; made the test explicitly select its normal webhook path without changing `.env`.
  Backend suite: 144 passed; frontend tests passed; production build succeeded with the existing
  bundle-size advisory. `.env` and `backend/data/` were not modified; no exchange requests were made
  by tests.
