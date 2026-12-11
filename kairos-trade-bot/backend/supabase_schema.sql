-- Run this in the Supabase SQL editor.
create table if not exists public.trades (
  id uuid primary key,
  user_id uuid not null references auth.users(id) on delete cascade,
  symbol text not null,
  side text not null default 'buy',
  qty numeric not null,
  entry numeric not null,
  exit numeric,
  stop_loss numeric not null,
  take_profit numeric not null,
  status text not null check (status in ('open','closed')),
  pnl numeric,
  fees numeric,
  score int,
  reasons jsonb,
  exit_reason text,
  mode text not null,
  opened_at timestamptz not null,
  closed_at timestamptz
);

create index if not exists trades_user_time on public.trades (user_id, opened_at desc);

-- Users can only read their own trades. The bot writes with the service key (bypasses RLS).
alter table public.trades enable row level security;
create policy "users read own trades" on public.trades
  for select using (auth.uid() = user_id);
