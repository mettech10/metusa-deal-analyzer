-- Allow an advisor conversation to be opened on a marketplace card.
-- Apply after 20261207_advisor_conversations.sql.

do $$
begin
  if exists (
    select 1 from information_schema.tables
    where table_schema = 'public' and table_name = 'advisor_conversations'
  ) then
    alter table public.advisor_conversations drop constraint if exists advisor_conversations_deal_source_check;
    alter table public.advisor_conversations
      add constraint advisor_conversations_deal_source_check
      check (deal_source is null or deal_source in ('saved_analyses', 'deals', 'marketplace_deals'));
  end if;
end $$;

notify pgrst, 'reload schema';
