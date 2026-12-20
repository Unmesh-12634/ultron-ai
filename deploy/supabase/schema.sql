-- Ultron persistent cloud database schema for Supabase Postgres
-- Run this once in Supabase Dashboard -> SQL Editor

create table if not exists public.ultron_memory (
  id bigserial primary key,
  fact text not null unique,
  ts double precision not null default extract(epoch from now())
);

create table if not exists public.ultron_reminders (
  id bigserial primary key,
  due double precision not null,
  text text not null,
  done integer not null default 0
);

create table if not exists public.ultron_kv (
  k text primary key,
  v text not null
);

alter table public.ultron_memory enable row level security;
alter table public.ultron_reminders enable row level security;
alter table public.ultron_kv enable row level security;
