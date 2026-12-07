-- Deal Advisor memory: conversations, messages, and short durable facts per user.
--
-- Flask uses the service role and bypasses RLS, so the API must still filter
-- every query with user_id = the signed-in user. These policies protect
-- direct access with a user JWT (auth.uid()).
--
-- Apply in the Supabase SQL editor or via the Supabase CLI, then
-- NOTIFY pgrst so PostgREST reloads the schema (included at the bottom).

create table if not exists public.advisor_conversations (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  deal_id uuid,
  deal_source text,
  title text not null default '',
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  constraint advisor_conversations_deal_source_check check (
    deal_source is null or deal_source in ('saved_analyses', 'deals')
  )
);

create index if not exists advisor_conversations_user_updated_idx
  on public.advisor_conversations (user_id, updated_at desc);

create table if not exists public.advisor_messages (
  id uuid primary key default gen_random_uuid(),
  conversation_id uuid not null references public.advisor_conversations(id) on delete cascade,
  user_id uuid not null references auth.users(id) on delete cascade,
  role text not null,
  content text not null,
  flags jsonb not null default '[]'::jsonb,
  created_at timestamptz not null default now(),
  constraint advisor_messages_role_check check (role in ('user', 'assistant')),
  constraint advisor_messages_flags_array check (jsonb_typeof(flags) = 'array')
);

create index if not exists advisor_messages_conversation_created_idx
  on public.advisor_messages (conversation_id, created_at);

create index if not exists advisor_messages_user_created_idx
  on public.advisor_messages (user_id, created_at desc);

-- One row per user. facts holds goals, strategies, areas, budget, notes.
-- The API also stores a server-only _usage counter in the same object.
create table if not exists public.advisor_user_memory (
  user_id uuid primary key references auth.users(id) on delete cascade,
  facts jsonb not null default '{}'::jsonb,
  updated_at timestamptz not null default now(),
  constraint advisor_user_memory_facts_object check (jsonb_typeof(facts) = 'object')
);

alter table public.advisor_conversations enable row level security;
alter table public.advisor_messages enable row level security;
alter table public.advisor_user_memory enable row level security;

create or replace function public.advisor_touch_updated_at()
returns trigger
language plpgsql
as $$
begin
  new.updated_at = now();
  return new;
end;
$$;

drop trigger if exists advisor_conversations_touch on public.advisor_conversations;
create trigger advisor_conversations_touch
  before update on public.advisor_conversations
  for each row
  execute function public.advisor_touch_updated_at();

drop trigger if exists advisor_user_memory_touch on public.advisor_user_memory;
create trigger advisor_user_memory_touch
  before update on public.advisor_user_memory
  for each row
  execute function public.advisor_touch_updated_at();

-- Policies are created only when missing so the migration can be re-run.
do $$
begin
  if not exists (
    select 1 from pg_policies
    where schemaname = 'public' and tablename = 'advisor_conversations'
      and policyname = 'Users can view own advisor conversations'
  ) then
    create policy "Users can view own advisor conversations"
      on public.advisor_conversations for select
      using (auth.uid() = user_id);
  end if;
  if not exists (
    select 1 from pg_policies
    where schemaname = 'public' and tablename = 'advisor_conversations'
      and policyname = 'Users can insert own advisor conversations'
  ) then
    create policy "Users can insert own advisor conversations"
      on public.advisor_conversations for insert
      with check (auth.uid() = user_id);
  end if;
  if not exists (
    select 1 from pg_policies
    where schemaname = 'public' and tablename = 'advisor_conversations'
      and policyname = 'Users can update own advisor conversations'
  ) then
    create policy "Users can update own advisor conversations"
      on public.advisor_conversations for update
      using (auth.uid() = user_id)
      with check (auth.uid() = user_id);
  end if;
  if not exists (
    select 1 from pg_policies
    where schemaname = 'public' and tablename = 'advisor_conversations'
      and policyname = 'Users can delete own advisor conversations'
  ) then
    create policy "Users can delete own advisor conversations"
      on public.advisor_conversations for delete
      using (auth.uid() = user_id);
  end if;

  if not exists (
    select 1 from pg_policies
    where schemaname = 'public' and tablename = 'advisor_messages'
      and policyname = 'Users can view own advisor messages'
  ) then
    create policy "Users can view own advisor messages"
      on public.advisor_messages for select
      using (auth.uid() = user_id);
  end if;
  if not exists (
    select 1 from pg_policies
    where schemaname = 'public' and tablename = 'advisor_messages'
      and policyname = 'Users can insert own advisor messages'
  ) then
    create policy "Users can insert own advisor messages"
      on public.advisor_messages for insert
      with check (
        auth.uid() = user_id
        and exists (
          select 1 from public.advisor_conversations c
          where c.id = conversation_id and c.user_id = auth.uid()
        )
      );
  end if;
  if not exists (
    select 1 from pg_policies
    where schemaname = 'public' and tablename = 'advisor_messages'
      and policyname = 'Users can delete own advisor messages'
  ) then
    create policy "Users can delete own advisor messages"
      on public.advisor_messages for delete
      using (auth.uid() = user_id);
  end if;

  if not exists (
    select 1 from pg_policies
    where schemaname = 'public' and tablename = 'advisor_user_memory'
      and policyname = 'Users can view own advisor memory'
  ) then
    create policy "Users can view own advisor memory"
      on public.advisor_user_memory for select
      using (auth.uid() = user_id);
  end if;
  if not exists (
    select 1 from pg_policies
    where schemaname = 'public' and tablename = 'advisor_user_memory'
      and policyname = 'Users can insert own advisor memory'
  ) then
    create policy "Users can insert own advisor memory"
      on public.advisor_user_memory for insert
      with check (auth.uid() = user_id);
  end if;
  if not exists (
    select 1 from pg_policies
    where schemaname = 'public' and tablename = 'advisor_user_memory'
      and policyname = 'Users can update own advisor memory'
  ) then
    create policy "Users can update own advisor memory"
      on public.advisor_user_memory for update
      using (auth.uid() = user_id)
      with check (auth.uid() = user_id);
  end if;
  if not exists (
    select 1 from pg_policies
    where schemaname = 'public' and tablename = 'advisor_user_memory'
      and policyname = 'Users can delete own advisor memory'
  ) then
    create policy "Users can delete own advisor memory"
      on public.advisor_user_memory for delete
      using (auth.uid() = user_id);
  end if;
end $$;

grant select, insert, update, delete on table public.advisor_conversations to authenticated, service_role;
grant select, insert, update, delete on table public.advisor_messages to authenticated, service_role;
grant select, insert, update, delete on table public.advisor_user_memory to authenticated, service_role;

notify pgrst, 'reload schema';
