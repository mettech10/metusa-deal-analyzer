-- Agent API keys (MCP server at /mcp + REST at /v1/agent/*).
--
-- Only a SHA-256 hash of each key is stored; the plaintext (mlz_live_...) is
-- shown to the user once at creation. Flask reads/writes this table with the
-- service role. Signed-in users may list their own keys (no hash exposure:
-- the column grant below excludes key_hash), but cannot insert or update —
-- creation and revocation go through Flask so hashing and limits are enforced.

create table if not exists public.agent_api_keys (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references auth.users(id) on delete cascade,
  user_email text,
  name text not null check (char_length(name) between 1 and 80),
  key_prefix text not null,
  key_hash text not null unique check (key_hash ~ '^[0-9a-f]{64}$'),
  created_at timestamptz not null default now(),
  last_used_at timestamptz,
  revoked_at timestamptz
);

create index if not exists idx_agent_api_keys_user
  on public.agent_api_keys (user_id, created_at desc);

-- Auth lookups hit (key_hash, revoked_at is null).
create index if not exists idx_agent_api_keys_active_hash
  on public.agent_api_keys (key_hash) where revoked_at is null;

alter table public.agent_api_keys enable row level security;

drop policy if exists "agent_api_keys_select_own" on public.agent_api_keys;
create policy "agent_api_keys_select_own"
  on public.agent_api_keys for select
  to authenticated
  using (auth.uid() = user_id);

revoke all on table public.agent_api_keys from anon, authenticated;
grant select (id, user_id, name, key_prefix, created_at, last_used_at, revoked_at)
  on table public.agent_api_keys to authenticated;
grant select, insert, update, delete on table public.agent_api_keys to service_role;

notify pgrst, 'reload schema';
