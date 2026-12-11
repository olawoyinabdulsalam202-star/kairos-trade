# Kairos Trade dashboard

## Local setup

1. Configure the project root `.env`: `SUPABASE_URL` supplies the Supabase project URL; set `VITE_SUPABASE_ANON_KEY` to the public anon/publishable key and `VITE_API_BASE_URL` to the API URL (normally `http://127.0.0.1:8000`).
2. From this directory, run `npm install`, `npm test`, and `npm run dev`.
3. Configure Supabase Auth URL settings to allow the local app origin and Google OAuth callback.
4. Configure the API server's `CORS_ORIGINS` with the exact app origins, comma-separated. Do not use `*`.
5. Apply `../backend/supabase/migrations/202612050001_dashboard_realtime.sql` in the Supabase SQL editor to enable trade and worker heartbeat events. The dashboard still polls the API every 30 seconds if Realtime is disconnected.

The Vite config reads the root `.env` but passes only the API URL, Supabase URL, and public anon key to browser code. Never use `SUPABASE_SERVICE_KEY` as the browser key.

The production host must serve `index.html` for dashboard paths such as `/dashboard`, `/settings`, and `/plans`. Set `VITE_API_BASE_URL` to the public API origin in the root `.env` at build time.

## Data and safety notes

- The dashboard uses the API for settings, exchange key metadata, bot status, and saved trades. Supabase client access is limited to the signed-in user's profile row and row-level-secured Realtime events. The browser receives only the public anon/publishable key; it must never receive the service-role key or `MASTER_KEY`.
- The API returns at most 500 trades per request. P&L, win rate, and the chart describe those loaded records, not an unbounded lifetime aggregate.
- There is no wallet-balance or candle endpoint in the current API. The UI does not invent a balance or market-price history; its TradingView Lightweight Chart plots cumulative realized P&L from persisted closed trades.
- Payment processing is not implemented. The plan screen displays the current plan and does not pretend its disabled plan actions changed the account.
- Exchange API key and secret fields are transient form values. They are cleared after a successful save, and the API returns only the key's last four characters.
