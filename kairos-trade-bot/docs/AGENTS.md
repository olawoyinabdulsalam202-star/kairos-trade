# Project rules for AI coding agents

Product: **Kairos Trade**, an automated crypto/forex trading bot with a web dashboard.
Owner: Abdul (solo developer, Nigeria). Stack: Python (FastAPI, ccxt, pandas), React + Vite + Tailwind,
Supabase (Postgres + Auth with Google), Telegram alerts.

## Safety rules (never break these)
1. Never enable live trading unless the task explicitly says so AND a server-side plan check passes. The Demo plan
   must never be able to reach a real account, enforced on the backend, not only in the UI.
2. Never log, print, return to a client, or commit API keys or secrets. Exchange keys are encrypted at rest
   (AES-256-GCM) with a master key from the server environment.
3. Reject exchange API keys that have withdrawal permission.
4. Every order must have a stop-loss. Prefer exchange-side stop orders over bot-side checks.
5. Do not promise profit anywhere in code, copy or UI. Sample data must be labeled as sample.
6. Keep `backend/bot/risk.py` strict and covered by tests. Any change to risk logic needs a test.

## Working rules
- Run `python -m pytest -q` from `backend/` before finishing; all tests must pass.
- Keep modules small. New exchange or scorer = new class behind the existing interface
  (`BaseExchange`, `scorer.score(symbol, df) -> Signal`).
- Config comes from environment variables (`backend/bot/config.py`). No secrets in code.
- Dependencies: add to `backend/requirements.txt`, prefer well-known libraries.
