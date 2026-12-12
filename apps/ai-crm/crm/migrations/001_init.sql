-- AI CRM schema. Money is in US cents ("credits"). Every statement is idempotent: migrations run on each start.

CREATE TABLE IF NOT EXISTS settings (
  id int PRIMARY KEY DEFAULT 1 CHECK (id = 1),
  company_name text, domain text, what_we_sell text,
  outcomes_text text,
  monthly_cap numeric,                       -- NULL = not agreed yet (ranked work off)
  base_daily_estimate numeric NOT NULL DEFAULT 20,   -- cents per connected person per day
  idle_days int NOT NULL DEFAULT 7,
  meeting_worth numeric NOT NULL DEFAULT 50000,      -- cents: value of one qualified meeting
  connector_call_cents numeric NOT NULL DEFAULT 0.2,
  schedule_on boolean NOT NULL DEFAULT false,
  backfill_months int NOT NULL DEFAULT 0,
  webhook_secret text, slack_url text, timezone text,
  admin_token_hash text,
  import_maps jsonb NOT NULL DEFAULT '{}'
);
INSERT INTO settings (id) VALUES (1) ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS members (
  id serial PRIMARY KEY, email text UNIQUE NOT NULL, name text, role text NOT NULL DEFAULT 'member',
  created_at timestamptz NOT NULL DEFAULT now());

CREATE TABLE IF NOT EXISTS sessions (
  id_hash text PRIMARY KEY, member_id int REFERENCES members(id) ON DELETE CASCADE,
  created_at timestamptz NOT NULL DEFAULT now(), expires_at timestamptz NOT NULL);

CREATE TABLE IF NOT EXISTS magic_links (
  hash text PRIMARY KEY, email text NOT NULL, expires_at timestamptz NOT NULL, used_at timestamptz);

CREATE TABLE IF NOT EXISTS runs (
  id serial PRIMARY KEY, job text NOT NULL, label text, trigger text, actor text, status text NOT NULL DEFAULT 'running',
  summary text, cost numeric NOT NULL DEFAULT 0, started_at timestamptz NOT NULL DEFAULT now(), ended_at timestamptz,
  undone_at timestamptz);
CREATE TABLE IF NOT EXISTS run_steps (
  id serial PRIMARY KEY, run_id int REFERENCES runs(id) ON DELETE CASCADE, at timestamptz NOT NULL DEFAULT now(),
  text text NOT NULL, data jsonb);

CREATE TABLE IF NOT EXISTS connections (
  id serial PRIMARY KEY, member_id int REFERENCES members(id) ON DELETE SET NULL,
  kind text NOT NULL, provider text NOT NULL DEFAULT 'pixelstaff', account text, address text, url text,
  status text NOT NULL DEFAULT 'pending', last_sync timestamptz, last_error text,
  cursor jsonb NOT NULL DEFAULT '{}', credential bytea, created_at timestamptz NOT NULL DEFAULT now());

CREATE TABLE IF NOT EXISTS companies (
  id serial PRIMARY KEY, name text, domain text, status text NOT NULL DEFAULT 'lead',
  relationship text, summary text, industry text, size text, location text, fit_score int, fit_reasons text,
  last_activity timestamptz, checked_at timestamptz, private boolean NOT NULL DEFAULT false,
  sample boolean NOT NULL DEFAULT false, merged_into int, ext_id text, created_run int,
  created_at timestamptz NOT NULL DEFAULT now());
CREATE UNIQUE INDEX IF NOT EXISTS companies_domain ON companies (lower(domain)) WHERE domain IS NOT NULL AND merged_into IS NULL;

CREATE TABLE IF NOT EXISTS people (
  id serial PRIMARY KEY, email text, alt_emails text[] NOT NULL DEFAULT '{}', name text, title text, phone text,
  url text, company_id int REFERENCES companies(id) ON DELETE SET NULL, role text,
  left_company boolean NOT NULL DEFAULT false, private boolean NOT NULL DEFAULT false,
  last_activity timestamptz, sample boolean NOT NULL DEFAULT false, merged_into int, ext_id text, created_run int,
  created_at timestamptz NOT NULL DEFAULT now());
CREATE UNIQUE INDEX IF NOT EXISTS people_email ON people (lower(email)) WHERE email IS NOT NULL AND merged_into IS NULL;

CREATE TABLE IF NOT EXISTS stages (
  id serial PRIMARY KEY, name text UNIQUE NOT NULL, position int NOT NULL, kind text NOT NULL, win_rate numeric);
INSERT INTO stages (name, position, kind, win_rate) VALUES
  ('New', 1, 'open', 0.1), ('Qualified', 2, 'open', 0.2), ('Meeting held', 3, 'open', 0.3),
  ('Proposal', 4, 'open', 0.5), ('Negotiation', 5, 'open', 0.7), ('Won', 6, 'won', 1), ('Lost', 7, 'lost', 0)
ON CONFLICT (name) DO NOTHING;

CREATE TABLE IF NOT EXISTS deals (
  id serial PRIMARY KEY, company_id int REFERENCES companies(id) ON DELETE SET NULL,
  person_id int REFERENCES people(id) ON DELETE SET NULL, name text, stage text NOT NULL DEFAULT 'New',
  status text NOT NULL DEFAULT 'open', amount numeric, expected_close date, closed_at timestamptz, next_step text,
  health text, waiting_on_us boolean NOT NULL DEFAULT false, why text, summary text, source text, owner_id int,
  learned boolean NOT NULL DEFAULT false, last_activity timestamptz, sample boolean NOT NULL DEFAULT false,
  merged_into int, ext_id text, created_run int, created_at timestamptz NOT NULL DEFAULT now());

CREATE TABLE IF NOT EXISTS items (
  id serial PRIMARY KEY, kind text NOT NULL, external_id text NOT NULL, thread_id text,
  connection_id int REFERENCES connections(id) ON DELETE SET NULL,
  company_id int REFERENCES companies(id) ON DELETE SET NULL, person_id int REFERENCES people(id) ON DELETE SET NULL,
  deal_id int REFERENCES deals(id) ON DELETE SET NULL, at timestamptz NOT NULL, direction text,
  subject text, body text, participants text[] NOT NULL DEFAULT '{}', meta jsonb NOT NULL DEFAULT '{}',
  read_at timestamptz, sample boolean NOT NULL DEFAULT false, created_run int,
  created_at timestamptz NOT NULL DEFAULT now(), UNIQUE (kind, external_id));
CREATE INDEX IF NOT EXISTS items_company ON items (company_id, at);

CREATE TABLE IF NOT EXISTS changes (
  id serial PRIMARY KEY, entity text NOT NULL, entity_id int NOT NULL, field text NOT NULL, old jsonb, new jsonb,
  actor text NOT NULL, actor_kind text NOT NULL, item_id int, quote text, source text, confidence numeric,
  run_id int, undone boolean NOT NULL DEFAULT false, at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS changes_record ON changes (entity, entity_id, field);
CREATE INDEX IF NOT EXISTS changes_run ON changes (run_id);

CREATE TABLE IF NOT EXISTS locks (
  entity text NOT NULL, entity_id int NOT NULL, field text NOT NULL, who text NOT NULL, run_id int,
  at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (entity, entity_id, field));

CREATE TABLE IF NOT EXISTS tasks (
  id serial PRIMARY KEY, kind text NOT NULL DEFAULT 'todo', title text NOT NULL, due date,
  status text NOT NULL DEFAULT 'open', company_id int REFERENCES companies(id) ON DELETE SET NULL,
  person_id int REFERENCES people(id) ON DELETE SET NULL, deal_id int REFERENCES deals(id) ON DELETE SET NULL,
  item_id int, quote text, source text, run_id int, sample boolean NOT NULL DEFAULT false, created_run int,
  created_at timestamptz NOT NULL DEFAULT now());

CREATE TABLE IF NOT EXISTS signals (
  id serial PRIMARY KEY, type text NOT NULL, text text, url text, source text, weight numeric NOT NULL DEFAULT 1,
  company_id int REFERENCES companies(id) ON DELETE SET NULL, person_id int REFERENCES people(id) ON DELETE SET NULL,
  deal_id int REFERENCES deals(id) ON DELETE SET NULL, item_id int, quote text, dedupe text UNIQUE,
  sample boolean NOT NULL DEFAULT false, created_run int, created_at timestamptz NOT NULL DEFAULT now());

CREATE TABLE IF NOT EXISTS outcomes (key text PRIMARY KEY, label text NOT NULL, target numeric, unit text,
  sample boolean NOT NULL DEFAULT false);
CREATE TABLE IF NOT EXISTS instructions (id serial PRIMARY KEY, text text NOT NULL, created_at timestamptz NOT NULL DEFAULT now());

CREATE TABLE IF NOT EXISTS plan_items (
  id serial PRIMARY KEY, day date NOT NULL, work_type text NOT NULL, entity text NOT NULL, entity_id int NOT NULL,
  title text, reason text, chance numeric, worth numeric, estimate numeric, score numeric,
  status text NOT NULL DEFAULT 'planned', result jsonb, actual_cost numeric NOT NULL DEFAULT 0, run_id int,
  requested boolean NOT NULL DEFAULT false, claimed_at timestamptz, created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (day, work_type, entity, entity_id));

CREATE TABLE IF NOT EXISTS scorecards (work_type text PRIMARY KEY, runs int NOT NULL DEFAULT 0,
  cost numeric NOT NULL DEFAULT 0, wins int NOT NULL DEFAULT 0);

CREATE TABLE IF NOT EXISTS questions (
  id serial PRIMARY KEY, text text NOT NULL, context text, entity text, entity_id int,
  status text NOT NULL DEFAULT 'open', answer text, run_id int, created_run int,
  created_at timestamptz NOT NULL DEFAULT now());

CREATE TABLE IF NOT EXISTS playbooks (version serial PRIMARY KEY, body text NOT NULL, run_id int, created_run int,
  created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS briefs (day date PRIMARY KEY, text text, body jsonb, run_id int,
  created_at timestamptz NOT NULL DEFAULT now());

CREATE TABLE IF NOT EXISTS drafts (
  id serial PRIMARY KEY, kind text NOT NULL, company_id int REFERENCES companies(id) ON DELETE SET NULL,
  person_id int REFERENCES people(id) ON DELETE SET NULL, deal_id int REFERENCES deals(id) ON DELETE SET NULL,
  to_addr text, subject text, body text NOT NULL, thread_id text, reply_to text,
  status text NOT NULL DEFAULT 'local', why text, run_id int, plan_item_id int, mailbox_draft_id text,
  created_run int, created_at timestamptz NOT NULL DEFAULT now());

CREATE TABLE IF NOT EXISTS jobs (
  id serial PRIMARY KEY, kind text NOT NULL, payload jsonb NOT NULL DEFAULT '{}', status text NOT NULL DEFAULT 'queued',
  note text, dedupe text UNIQUE, heartbeat timestamptz, error text, created_at timestamptz NOT NULL DEFAULT now(),
  started_at timestamptz, ended_at timestamptz);
-- one running job across every process: the database refuses a second one
CREATE UNIQUE INDEX IF NOT EXISTS jobs_one_running ON jobs ((true)) WHERE status = 'running';

CREATE TABLE IF NOT EXISTS agent_tokens (
  id serial PRIMARY KEY, name text UNIQUE NOT NULL, hash text UNIQUE NOT NULL, prefix text NOT NULL,
  scope text NOT NULL, last_used timestamptz, revoked_at timestamptz, created_at timestamptz NOT NULL DEFAULT now());

CREATE TABLE IF NOT EXISTS ledger (
  id serial PRIMARY KEY, run_id int, plan_item_id int, what text NOT NULL, cost numeric NOT NULL,
  ref text UNIQUE, base boolean NOT NULL, model text, input_tokens int, output_tokens int,
  at timestamptz NOT NULL DEFAULT now());

CREATE TABLE IF NOT EXISTS audit (
  id serial PRIMARY KEY, actor text NOT NULL, action text NOT NULL, entity text, entity_id int, detail jsonb,
  at timestamptz NOT NULL DEFAULT now());

CREATE TABLE IF NOT EXISTS privacy_rules (
  id serial PRIMARY KEY, kind text NOT NULL, value text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (kind, value));

-- read-only query surface: views without private records or secret columns, in their own schema
CREATE SCHEMA IF NOT EXISTS crm_ro;
CREATE OR REPLACE VIEW crm_ro.companies AS SELECT id, name, domain, status, relationship, summary, industry, size,
  location, fit_score, last_activity, created_at FROM public.companies WHERE NOT private AND merged_into IS NULL;
CREATE OR REPLACE VIEW crm_ro.people AS SELECT id, email, name, title, company_id, role, left_company, last_activity,
  created_at FROM public.people WHERE NOT private AND merged_into IS NULL;
CREATE OR REPLACE VIEW crm_ro.deals AS SELECT d.id, d.company_id, d.person_id, d.name, d.stage, d.status, d.amount,
  d.expected_close, d.closed_at, d.next_step, d.health, d.waiting_on_us, d.source, d.last_activity, d.created_at
  FROM public.deals d LEFT JOIN public.companies c ON c.id = d.company_id
  WHERE d.merged_into IS NULL AND NOT coalesce(c.private, false);
CREATE OR REPLACE VIEW crm_ro.stages AS SELECT name, position, kind, win_rate FROM public.stages;
CREATE OR REPLACE VIEW crm_ro.items AS SELECT i.id, i.kind, i.company_id, i.person_id, i.deal_id, i.at, i.direction,
  i.subject FROM public.items i LEFT JOIN public.companies c ON c.id = i.company_id
  LEFT JOIN public.people p ON p.id = i.person_id
  WHERE NOT coalesce(c.private, false) AND NOT coalesce(p.private, false);
CREATE OR REPLACE VIEW crm_ro.tasks AS SELECT t.id, t.kind, t.title, t.due, t.status, t.company_id, t.deal_id
  FROM public.tasks t LEFT JOIN public.companies c ON c.id = t.company_id WHERE NOT coalesce(c.private, false);
CREATE OR REPLACE VIEW crm_ro.signals AS SELECT s.id, s.type, s.text, s.company_id, s.deal_id, s.created_at
  FROM public.signals s LEFT JOIN public.companies c ON c.id = s.company_id WHERE NOT coalesce(c.private, false);
CREATE OR REPLACE VIEW crm_ro.drafts AS SELECT d.id, d.kind, d.company_id, d.deal_id, d.subject, d.status, d.created_at
  FROM public.drafts d LEFT JOIN public.companies c ON c.id = d.company_id WHERE NOT coalesce(c.private, false);
CREATE OR REPLACE VIEW crm_ro.plan_items AS SELECT id, day, work_type, title, chance, worth, estimate, score, status,
  actual_cost FROM public.plan_items;
CREATE OR REPLACE VIEW crm_ro.runs AS SELECT id, job, label, status, cost, started_at, ended_at, undone_at FROM public.runs;
CREATE OR REPLACE VIEW crm_ro.ledger AS SELECT id, run_id, what, cost, base, at FROM public.ledger;
CREATE OR REPLACE VIEW crm_ro.outcomes AS SELECT key, label, target, unit FROM public.outcomes;
