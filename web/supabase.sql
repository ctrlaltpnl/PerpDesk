-- Perp Desk web accounts: run this once in your Supabase project (SQL Editor, New query, paste, Run).
-- One row per account holding its wallet list. Each signed-in person can only read and write their own row.
create table if not exists public.perp_desk_data (
  user_id    uuid primary key default auth.uid() references auth.users (id) on delete cascade,
  data       jsonb not null default '{}'::jsonb,
  updated_at timestamptz not null default now()
);

alter table public.perp_desk_data enable row level security;

drop policy if exists "read own wallets"   on public.perp_desk_data;
drop policy if exists "add own wallets"    on public.perp_desk_data;
drop policy if exists "change own wallets" on public.perp_desk_data;
drop policy if exists "delete own wallets" on public.perp_desk_data;

create policy "read own wallets"   on public.perp_desk_data for select to authenticated using ((select auth.uid()) = user_id);
create policy "add own wallets"    on public.perp_desk_data for insert to authenticated with check ((select auth.uid()) = user_id);
create policy "change own wallets" on public.perp_desk_data for update to authenticated using ((select auth.uid()) = user_id) with check ((select auth.uid()) = user_id);
create policy "delete own wallets" on public.perp_desk_data for delete to authenticated using ((select auth.uid()) = user_id);

-- signed-out visitors can't touch the table at all
revoke all on public.perp_desk_data from anon;
grant select, insert, update, delete on public.perp_desk_data to authenticated;
