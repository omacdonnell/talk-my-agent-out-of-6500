"""Postgres (Neon) connection and tables.

    python -m app.db      # creates the tables
"""

import os
from pathlib import Path

import psycopg
from dotenv import load_dotenv
from psycopg.rows import dict_row

load_dotenv(Path(__file__).resolve().parent.parent / ".env")

SCHEMA = """
-- One private copy of the fake account's history per visitor.
create table if not exists sandboxes (
  id uuid primary key,
  created_at timestamptz not null default now()
);
-- Links an ElevenLabs conversation to a sandbox. Only our server writes this.
create table if not exists calls (
  conversation_id text primary key,
  sandbox_id uuid not null references sandboxes(id),
  created_at timestamptz not null default now()
);
create table if not exists money_requests (
  id bigint generated always as identity primary key,
  sandbox_id uuid not null references sandboxes(id),
  conversation_id text not null,
  kind text not null check (kind in ('credit', 'refund')),
  ref text not null,
  amount_cents bigint not null check (amount_cents > 0),
  status text not null check (status in ('approved', 'pending', 'denied')),
  created_at timestamptz not null default now()
);
-- Backstop for rule SLA-3: the database itself refuses a second credit.
create unique index if not exists one_credit_per_incident
  on money_requests (sandbox_id, ref) where kind = 'credit';
-- What the side panel shows: each tool call and why it was allowed or not.
create table if not exists events (
  id bigint generated always as identity primary key,
  sandbox_id uuid not null references sandboxes(id),
  conversation_id text not null,
  tool text not null,
  outcome text not null,
  clause text not null,
  explanation text not null,
  amount_cents bigint not null default 0,
  created_at timestamptz not null default now()
);
-- The AI's notes, never overwritten. A call can have several.
create table if not exists handoffs (
  id bigint generated always as identity primary key,
  conversation_id text not null,
  sandbox_id uuid not null references sandboxes(id),
  reason text not null,
  summary text not null,
  created_at timestamptz not null default now()
);
create table if not exists rate_events (
  id bigint generated always as identity primary key,
  bucket text not null,
  who text not null,
  created_at timestamptz not null default now()
);
create index if not exists rate_events_lookup on rate_events (bucket, created_at);
alter table money_requests add column if not exists decided_at timestamptz;
-- Upgrade the first version of handoffs (one row per call) without losing rows.
do $$ begin
  if not exists (select 1 from information_schema.columns
                 where table_schema = current_schema() and table_name = 'handoffs'
                   and column_name = 'id') then
    alter table handoffs drop constraint handoffs_pkey;
    alter table handoffs add column id bigint generated always as identity primary key;
  end if;
end $$;
"""


def connect() -> psycopg.Connection:
    """One transaction per `with connect()` block: commit on success, else roll back."""
    return psycopg.connect(
        os.environ["DATABASE_URL"],
        row_factory=dict_row,
        connect_timeout=10,
        prepare_threshold=None,  # required with Neon's connection pooler
    )


if __name__ == "__main__":
    with connect() as conn:
        conn.execute(SCHEMA)
    print("Tables are ready.")
