-- Kairos multi-user data model. All writes from trusted services use the service role.
create table if not exists public.profiles (
  user_id uuid primary key references auth.users(id) on delete cascade,
  plan text not null default 'demo' check (plan in ('demo','pro','elite')),
  telegram_chat_id text
);
alter table public.profiles enable row level security;
drop policy if exists "profiles own rows" on public.profiles;
create policy "profiles own rows" on public.profiles for select using (auth.uid() = user_id);

create table if not exists public.exchange_keys (
  id uuid primary key default gen_random_uuid(), user_id uuid not null references auth.users(id) on delete cascade,
  exchange text not null check (exchange in ('bybit','binance')),
  mode text not null check (mode in ('demo','live')),
  encrypted_key text not null, encrypted_secret text not null, last4 text not null,
  created_at timestamptz not null default now(), unique(user_id, exchange, mode)
);
alter table public.exchange_keys enable row level security;
drop policy if exists "exchange keys own rows" on public.exchange_keys;
create policy "exchange keys own rows" on public.exchange_keys for select using (auth.uid() = user_id);

create table if not exists public.bot_settings (
  user_id uuid primary key references auth.users(id) on delete cascade,
  exchange_key_id uuid references public.exchange_keys(id) on delete set null,
  symbols text[] not null default array['BTC/USDT','ETH/USDT'], timeframe text not null default '15m',
  stop_loss_pct numeric not null default 1.5, take_profit_pct numeric not null default 3.0,
  risk_per_trade_pct numeric not null default 1.0, max_position_pct numeric not null default 20,
  max_open_trades integer not null default 3, daily_loss_limit numeric not null default 300,
  min_score integer not null default 70, mode text not null default 'demo' check (mode in ('demo','live')),
  enabled boolean not null default false, emergency_stop boolean not null default false
);
alter table public.bot_settings enable row level security;
drop policy if exists "bot settings own rows" on public.bot_settings;
create policy "bot settings own rows" on public.bot_settings for select using (auth.uid() = user_id);

create table if not exists public.bot_heartbeats (
  user_id uuid primary key references auth.users(id) on delete cascade,
  last_seen timestamptz not null default now(), status text not null default 'offline', halt_reason text
);
alter table public.bot_heartbeats enable row level security;
create policy "heartbeats own rows" on public.bot_heartbeats for select using (auth.uid() = user_id);

create table if not exists public.telegram_connect_codes (
  code text primary key, user_id uuid not null references auth.users(id) on delete cascade,
  expires_at timestamptz not null, used_at timestamptz
);
alter table public.telegram_connect_codes enable row level security;
-- One-time codes are service-role only; end users cannot mint or consume them directly.

alter table public.trades enable row level security;
drop policy if exists "users read own trades" on public.trades;
create policy "users read own trades" on public.trades for select using (auth.uid() = user_id);
