-- End-user writes must pass through the API so plan checks cannot be bypassed
-- by writing directly to Supabase REST. RLS policies remain enabled as defense
-- in depth; the API uses the server-only service role with explicit user filters.
revoke insert, update, delete on
  public.profiles, public.exchange_keys, public.bot_settings,
  public.bot_heartbeats, public.trades, public.telegram_connect_codes
from anon, authenticated;
