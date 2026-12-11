-- Phase 2, Step 1: tighten the existing multi-user schema.
-- The preceding migration creates these tables and initial read-only policies.

alter table public.profiles
  add column if not exists created_at timestamptz not null default now();

alter table public.profiles enable row level security;
alter table public.exchange_keys enable row level security;
alter table public.bot_settings enable row level security;
alter table public.bot_heartbeats enable row level security;
alter table public.trades enable row level security;
alter table public.telegram_connect_codes enable row level security;

-- Keep plan changes server-managed: authenticated users can only update their
-- own Telegram chat id, and may only self-create a demo profile.
revoke update on public.profiles from authenticated;
grant update (telegram_chat_id) on public.profiles to authenticated;

alter table public.bot_settings
  add constraint bot_settings_symbols_nonempty check (cardinality(symbols) > 0),
  add constraint bot_settings_stop_loss_pct_bounds check (stop_loss_pct > 0 and stop_loss_pct < 50),
  add constraint bot_settings_take_profit_pct_positive check (take_profit_pct > 0),
  add constraint bot_settings_risk_per_trade_pct_bounds check (risk_per_trade_pct > 0 and risk_per_trade_pct <= 5),
  add constraint bot_settings_max_position_pct_bounds check (max_position_pct > 0 and max_position_pct <= 100),
  add constraint bot_settings_max_open_trades_bounds check (max_open_trades between 1 and 10),
  add constraint bot_settings_daily_loss_limit_positive check (daily_loss_limit > 0),
  add constraint bot_settings_min_score_bounds check (min_score between 0 and 100),
  add constraint bot_settings_mode_allowed check (mode in ('demo', 'live'));

-- Ensure a settings row can only point at one of its owner's exchange keys.
alter table public.exchange_keys
  add constraint exchange_keys_id_user_id_unique unique (id, user_id);
alter table public.bot_settings
  drop constraint bot_settings_exchange_key_id_fkey,
  add constraint bot_settings_exchange_key_owner_fkey
    foreign key (exchange_key_id, user_id)
    references public.exchange_keys (id, user_id) on delete set null (exchange_key_id);

-- RLS policies explicitly scope every operation to the authenticated owner.
-- Replacing the initial read policies also adds the requested write policies.
drop policy if exists "profiles own rows" on public.profiles;
create policy "profiles select own rows" on public.profiles
  for select to authenticated using (auth.uid() = user_id);
create policy "profiles insert own demo row" on public.profiles
  for insert to authenticated with check (auth.uid() = user_id and plan = 'demo');
create policy "profiles update own row" on public.profiles
  for update to authenticated using (auth.uid() = user_id) with check (auth.uid() = user_id);
create policy "profiles delete own rows" on public.profiles
  for delete to authenticated using (auth.uid() = user_id);

drop policy if exists "exchange keys own rows" on public.exchange_keys;
create policy "exchange keys select own rows" on public.exchange_keys
  for select to authenticated using (auth.uid() = user_id);
create policy "exchange keys insert own rows" on public.exchange_keys
  for insert to authenticated with check (auth.uid() = user_id);
create policy "exchange keys update own rows" on public.exchange_keys
  for update to authenticated using (auth.uid() = user_id) with check (auth.uid() = user_id);
create policy "exchange keys delete own rows" on public.exchange_keys
  for delete to authenticated using (auth.uid() = user_id);

drop policy if exists "bot settings own rows" on public.bot_settings;
create policy "bot settings select own rows" on public.bot_settings
  for select to authenticated using (auth.uid() = user_id);
create policy "bot settings insert own rows" on public.bot_settings
  for insert to authenticated with check (auth.uid() = user_id);
create policy "bot settings update own rows" on public.bot_settings
  for update to authenticated using (auth.uid() = user_id) with check (auth.uid() = user_id);
create policy "bot settings delete own rows" on public.bot_settings
  for delete to authenticated using (auth.uid() = user_id);

drop policy if exists "heartbeats own rows" on public.bot_heartbeats;
create policy "heartbeats select own rows" on public.bot_heartbeats
  for select to authenticated using (auth.uid() = user_id);
create policy "heartbeats insert own rows" on public.bot_heartbeats
  for insert to authenticated with check (auth.uid() = user_id);
create policy "heartbeats update own rows" on public.bot_heartbeats
  for update to authenticated using (auth.uid() = user_id) with check (auth.uid() = user_id);
create policy "heartbeats delete own rows" on public.bot_heartbeats
  for delete to authenticated using (auth.uid() = user_id);

-- Keep the existing trades table and its read policy, and scope user writes too.
drop policy if exists "users read own trades" on public.trades;
create policy "trades select own rows" on public.trades
  for select to authenticated using (auth.uid() = user_id);
create policy "trades insert own rows" on public.trades
  for insert to authenticated with check (auth.uid() = user_id);
create policy "trades update own rows" on public.trades
  for update to authenticated using (auth.uid() = user_id) with check (auth.uid() = user_id);
create policy "trades delete own rows" on public.trades
  for delete to authenticated using (auth.uid() = user_id);

-- The earlier Telegram connect-code table is also user-scoped.
drop policy if exists "telegram connect codes own rows" on public.telegram_connect_codes;
create policy "telegram codes select own rows" on public.telegram_connect_codes
  for select to authenticated using (auth.uid() = user_id);
create policy "telegram codes insert own rows" on public.telegram_connect_codes
  for insert to authenticated with check (auth.uid() = user_id);
create policy "telegram codes update own rows" on public.telegram_connect_codes
  for update to authenticated using (auth.uid() = user_id) with check (auth.uid() = user_id);
create policy "telegram codes delete own rows" on public.telegram_connect_codes
  for delete to authenticated using (auth.uid() = user_id);

grant select, insert, delete on public.profiles to authenticated;
grant update (telegram_chat_id) on public.profiles to authenticated;
grant select, insert, update, delete on
  public.exchange_keys, public.bot_settings, public.bot_heartbeats, public.trades,
  public.telegram_connect_codes
to authenticated;
