-- Ultron persistent cloud database schema for Supabase Postgres (per-user isolated)
-- Run this once in Supabase Dashboard -> SQL Editor

create table if not exists public.ultron_memory (
  id bigserial primary key,
  user_id text not null default 'default',
  fact text not null,
  ts double precision not null default extract(epoch from now()),
  unique (user_id, fact)
);

create index if not exists idx_ultron_memory_user on public.ultron_memory (user_id, id desc);

create table if not exists public.ultron_reminders (
  id bigserial primary key,
  user_id text not null default 'default',
  due double precision not null,
  text text not null,
  done integer not null default 0
);

create index if not exists idx_ultron_reminders_user_due on public.ultron_reminders (user_id, done, due);

create table if not exists public.ultron_kv (
  user_id text not null default 'default',
  k text not null,
  v text not null,
  primary key (user_id, k)
);

alter table public.ultron_memory enable row level security;
alter table public.ultron_reminders enable row level security;
alter table public.ultron_kv enable row level security;
