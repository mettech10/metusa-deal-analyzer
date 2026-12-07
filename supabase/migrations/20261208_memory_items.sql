-- Unified memory. Old tables stay; this copies current rows and does not drop them.
-- Apply after 20261207_advisor_conversations.sql.

create table if not exists public.memory_items (
  id uuid primary key default gen_random_uuid(),
  scope text not null check (scope in ('platform', 'user', 'deal')),
  subject_id text not null,
  user_id uuid null references auth.users(id) on delete cascade,
  kind text not null,
  key text not null,
  content jsonb not null default '{}'::jsonb,
  summary text,
  source text not null,
  confidence numeric null check (confidence is null or (confidence >= 0 and confidence <= 1)),
  methodology_version text null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  expires_at timestamptz null,
  unique (scope, subject_id, kind, key)
);

create index if not exists memory_items_scope_subject_idx
  on public.memory_items (scope, subject_id);

create index if not exists memory_items_user_scope_idx
  on public.memory_items (user_id, scope);

create index if not exists memory_items_kind_updated_idx
  on public.memory_items (kind, updated_at desc);

alter table public.memory_items enable row level security;

create or replace function public.memory_touch_updated_at()
returns trigger
language plpgsql
as $$
begin
  new.updated_at = now();
  return new;
end;
$$;

drop trigger if exists memory_items_touch on public.memory_items;
create trigger memory_items_touch
  before update on public.memory_items
  for each row
  execute function public.memory_touch_updated_at();

do $$
begin
  if not exists (
    select 1 from pg_policies
    where schemaname = 'public' and tablename = 'memory_items'
      and policyname = 'Users can view own memory items'
  ) then
    create policy "Users can view own memory items"
      on public.memory_items for select
      using (auth.uid() = user_id);
  end if;
end $$;

-- Profile facts copied off advisor_user_memory. The _usage counter stays there.
do $$
begin
  if exists (
    select 1 from information_schema.tables
    where table_schema = 'public' and table_name = 'advisor_user_memory'
  ) then
    insert into public.memory_items (scope, subject_id, user_id, kind, key, content, summary, source, methodology_version)
    select
      'user',
      user_id::text,
      user_id,
      'profile',
      'facts',
      coalesce(facts, '{}'::jsonb) - '_usage',
      'Profile facts migrated from advisor memory',
      'advisor',
      '2026.12-v1'
    from public.advisor_user_memory
    on conflict (scope, subject_id, kind, key) do nothing;
  end if;
end $$;

-- Platform tables, when they exist. The whole row is stored; nothing is dropped.
do $$
declare
  spec record;
begin
  for spec in
    select * from (values
      ('platform_benchmarks', 'benchmark'),
      ('deal_patterns', 'deal_pattern'),
      ('area_intelligence', 'area_intelligence')
    ) as t(table_name, kind)
  loop
    if exists (
      select 1 from information_schema.tables
      where table_schema = 'public' and table_name = spec.table_name
    ) then
      execute format(
        $sql$
          insert into public.memory_items (scope, subject_id, user_id, kind, key, content, summary, source, methodology_version)
          select
            'platform',
            coalesce(
              nullif(to_jsonb(src)->>'postcode_district', ''),
              nullif(to_jsonb(src)->>'district', ''),
              nullif(to_jsonb(src)->>'postcode', ''),
              'global'
            ),
            null,
            %L,
            coalesce(nullif(to_jsonb(src)->>'id', ''), md5(to_jsonb(src)::text)),
            to_jsonb(src),
            %L,
            'pipeline',
            '2026.12-v1'
          from public.%I src
          on conflict (scope, subject_id, kind, key) do nothing
        $sql$,
        spec.kind,
        spec.kind || ' row',
        spec.table_name
      );
    end if;
  end loop;
end $$;

notify pgrst, 'reload schema';
