-- Marketplace cards. No column holds a portal photo or a portal image URL.
-- Writes are service-role only. Signed-in users can read live rows.

create table if not exists public.marketplace_deals (
  id uuid primary key default gen_random_uuid(),
  property_id uuid null references public.properties(id) on delete set null,
  source_type text not null check (source_type in ('finder', 'screener', 'user_submitted')),
  source_ref text null,
  strategy text not null check (strategy in ('btl', 'hmo', 'brrrr', 'flip', 'sa', 'r2r', 'development')),
  area_label text not null,
  postcode_district text not null,
  lat numeric null,
  lng numeric null,
  asking_price numeric not null,
  end_value numeric null,
  bmv_pct numeric null,
  money_in numeric null,
  monthly_cashflow numeric null,
  cash_roi_pct numeric null,
  gross_yield_pct numeric null,
  score numeric not null,
  score_label text not null,
  badge text not null check (badge in ('Good', 'Fair', 'Poor')),
  comp_count int null,
  comp_confidence text null,
  summary text not null,
  gates jsonb not null default '{}'::jsonb,
  flags jsonb not null default '[]'::jsonb,
  image_kind text not null check (image_kind in ('streetview', 'placeholder')),
  methodology_version text not null,
  status text not null default 'live' check (status in ('live', 'expired', 'withdrawn', 'held')),
  held_reason text null,
  first_seen timestamptz default now(),
  updated_at timestamptz default now(),
  expires_at timestamptz null
);

create index if not exists marketplace_deals_status_score_idx
  on public.marketplace_deals (status, score desc);

create index if not exists marketplace_deals_district_idx
  on public.marketplace_deals (postcode_district);

create index if not exists marketplace_deals_strategy_idx
  on public.marketplace_deals (strategy);

create unique index if not exists marketplace_deals_source_ref_uidx
  on public.marketplace_deals (source_type, source_ref)
  where source_ref is not null;

alter table public.marketplace_deals enable row level security;

create or replace function public.memory_touch_updated_at()
returns trigger
language plpgsql
as $$
begin
  new.updated_at = now();
  return new;
end;
$$;

drop trigger if exists marketplace_deals_touch on public.marketplace_deals;
create trigger marketplace_deals_touch
  before update on public.marketplace_deals
  for each row
  execute function public.memory_touch_updated_at();

do $$
begin
  if not exists (
    select 1 from pg_policies
    where schemaname = 'public' and tablename = 'marketplace_deals'
      and policyname = 'Authenticated users can view live marketplace deals'
  ) then
    create policy "Authenticated users can view live marketplace deals"
      on public.marketplace_deals for select
      to authenticated
      using (status = 'live');
  end if;
end $$;

notify pgrst, 'reload schema';
