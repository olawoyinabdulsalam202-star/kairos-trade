# Worker operations

## Configuration

- Keep `ALLOW_LIVE=false` unless the service is intentionally serving eligible Pro/Elite accounts
  that have explicitly confirmed live mode. This flag is a server-side gate, not a global mode
  switch; every account must still have matching key mode and plan checks.
- Set `WORKER_HEALTHCHECK_URL` to a private ping URL from an external uptime monitor. Use the
  monitor's ping/check URL, not an API credential. The worker sends a ping only after a successful
  Supabase settings poll, at `WORKER_HEALTHCHECK_INTERVAL` seconds (minimum 30). A stopped worker
  then misses scheduled pings and is detected by the external monitor.
- Worker logs are JSON lines on stdout and in `data/logs/worker.log`. The file rotates at 5 MB and
  keeps three backups. Set `WORKER_LOG_DIR` to a persistent writable path if it should live outside
  the default data volume.

## Graceful restart and reconciliation

The worker handles SIGTERM by stopping new entries, waiting for in-flight order/protection work,
saving per-user state and leaving open positions in place. Allow up to two minutes for container
shutdown; do not use `docker kill` for a normal restart.

```sh
# Run these commands from the project root beside docker-compose.yml and .env.
docker compose stop --timeout 120 worker
docker compose up -d --build worker
docker compose logs --tail=100 -f worker
```

On startup, enabled users are reconciled as their isolated loops are created. The worker also scans
persisted open trades for disabled users and reconciles those users' exchange balances and
protection once without restarting their trading loops. Reconciliation failures are logged by user
and alerted to that user; other users continue. Check `/status` for each account and confirm any
open position and protective orders on its exchange before treating the restart as healthy.

For live accounts, preserve the server `ALLOW_LIVE` flag and that user's Pro/Elite plan and live key
mode during restart so the worker can reconnect and reconcile. Turning the flag off is a fail-closed
choice: the worker will refuse to construct a live exchange client. Existing exchange-side orders
remain at the exchange, but the worker cannot monitor or reconcile that account until authorized
again. Accounts without exchange-side stop support rely on the worker staying online for stop-loss
monitoring; the bot sends an explicit warning for those positions.
