-- Enable per-user trade and worker status updates consumed by the dashboard.
-- RLS policies from the multi-user migration still control which rows can be read.
do $$
begin
  if exists (select 1 from pg_publication where pubname = 'supabase_realtime') then
    if not exists (
      select 1 from pg_publication_tables
      where pubname = 'supabase_realtime'
        and schemaname = 'public'
        and tablename = 'trades'
    ) then
      alter publication supabase_realtime add table public.trades;
    end if;
    if not exists (
      select 1 from pg_publication_tables
      where pubname = 'supabase_realtime'
        and schemaname = 'public'
        and tablename = 'bot_heartbeats'
    ) then
      alter publication supabase_realtime add table public.bot_heartbeats;
    end if;
  end if;
end
$$;
