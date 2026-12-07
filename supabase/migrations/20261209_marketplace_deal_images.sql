-- Listing photo URL on marketplace cards.
-- Stores the scraped listing's main photo URL only. Bytes are not copied.
-- image_source is the display choice: listing, then streetview, then placeholder.
-- image_kind stays the map fallback (streetview | placeholder) from the
-- earlier migration.

alter table public.marketplace_deals
  add column if not exists image_url text;

alter table public.marketplace_deals
  add column if not exists image_source text;

update public.marketplace_deals
set image_source = case
  when image_url is not null and btrim(image_url) <> '' then 'listing'
  when lat is not null and lng is not null then 'streetview'
  when image_kind in ('streetview', 'placeholder') then image_kind
  else 'placeholder'
end
where image_source is null;

alter table public.marketplace_deals
  alter column image_source set default 'placeholder';

do $$
begin
  if not exists (
    select 1 from pg_constraint
    where conname = 'marketplace_deals_image_source_check'
  ) then
    alter table public.marketplace_deals
      add constraint marketplace_deals_image_source_check
      check (image_source is null or image_source in ('listing', 'streetview', 'placeholder'));
  end if;
end $$;

notify pgrst, 'reload schema';
