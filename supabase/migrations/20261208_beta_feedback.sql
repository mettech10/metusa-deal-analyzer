-- Feedback the reflection agent already reads: rating, comment, strategy, created_at.
-- Creates the table when it is missing and adds any column that is not there yet.

create table if not exists public.beta_feedback (
  id uuid primary key default gen_random_uuid(),
  user_id uuid null references auth.users(id) on delete set null,
  rating text not null check (rating in ('positive', 'negative')),
  comment text null,
  strategy text null,
  target_type text not null check (target_type in ('analysis', 'marketplace_deal', 'advisor_message')),
  target_id text null,
  methodology_version text null,
  score_total numeric null,
  created_at timestamptz default now(),
  constraint beta_feedback_comment_length check (comment is null or char_length(comment) <= 1000)
);

alter table public.beta_feedback add column if not exists user_id uuid references auth.users(id) on delete set null;
alter table public.beta_feedback add column if not exists rating text;
alter table public.beta_feedback add column if not exists comment text;
alter table public.beta_feedback add column if not exists strategy text;
alter table public.beta_feedback add column if not exists target_type text;
alter table public.beta_feedback add column if not exists target_id text;
alter table public.beta_feedback add column if not exists methodology_version text;
alter table public.beta_feedback add column if not exists score_total numeric;
alter table public.beta_feedback add column if not exists created_at timestamptz default now();

do $$
begin
  if not exists (
    select 1 from pg_constraint
    where conname = 'beta_feedback_rating_check'
  ) then
    alter table public.beta_feedback
      add constraint beta_feedback_rating_check check (rating in ('positive', 'negative'));
  end if;
exception when duplicate_object then
  null;
end $$;

do $$
begin
  if not exists (
    select 1 from pg_constraint
    where conname = 'beta_feedback_target_type_check'
  ) then
    alter table public.beta_feedback
      add constraint beta_feedback_target_type_check
      check (target_type in ('analysis', 'marketplace_deal', 'advisor_message'));
  end if;
exception when duplicate_object then
  null;
end $$;

do $$
begin
  if not exists (
    select 1 from pg_constraint
    where conname = 'beta_feedback_comment_length'
  ) then
    alter table public.beta_feedback
      add constraint beta_feedback_comment_length check (comment is null or char_length(comment) <= 1000);
  end if;
exception when duplicate_object then
  null;
end $$;

alter table public.beta_feedback enable row level security;

do $$
begin
  if not exists (
    select 1 from pg_policies
    where schemaname = 'public' and tablename = 'beta_feedback'
      and policyname = 'Users can insert own feedback'
  ) then
    create policy "Users can insert own feedback"
      on public.beta_feedback for insert
      to authenticated
      with check (auth.uid() = user_id);
  end if;
  if not exists (
    select 1 from pg_policies
    where schemaname = 'public' and tablename = 'beta_feedback'
      and policyname = 'Users can view own feedback'
  ) then
    create policy "Users can view own feedback"
      on public.beta_feedback for select
      to authenticated
      using (auth.uid() = user_id);
  end if;
end $$;

notify pgrst, 'reload schema';
