-- Legal workflow is separate from accounting. No historical statuses or balances are rewritten.
ALTER TABLE users DROP CONSTRAINT IF EXISTS users_role_check;
ALTER TABLE users ADD CONSTRAINT users_role_check CHECK (role IN ('admin','manager','client','lawyer'));
CREATE TABLE collection_access (
 user_id integer REFERENCES users(id), org_id integer REFERENCES organizations(id),
 PRIMARY KEY(user_id,org_id)
);
CREATE TABLE collection_bankruptcies (
 id bigserial PRIMARY KEY, member_id integer NOT NULL REFERENCES members(id),
 data jsonb NOT NULL DEFAULT '{}', version integer NOT NULL DEFAULT 1,
 created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX collection_bankruptcy_member ON collection_bankruptcies(member_id);
CREATE TABLE collection_cases (
 id bigserial PRIMARY KEY, loan_id integer NOT NULL UNIQUE REFERENCES loans(id),
 org_id integer NOT NULL REFERENCES organizations(id), owner_id integer REFERENCES users(id),
 stage text NOT NULL DEFAULT 'pretrial' CHECK(stage IN ('pretrial','court','execution_ready','execution','repeat','settlement','closed')),
 priority text NOT NULL DEFAULT 'normal' CHECK(priority IN ('normal','high','urgent')),
 next_action text NOT NULL DEFAULT '', next_date date, close_basis text,
 version integer NOT NULL DEFAULT 1, created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE collection_records (
 id bigserial PRIMARY KEY, case_id bigint NOT NULL REFERENCES collection_cases(id),
 kind text NOT NULL CHECK(kind IN ('action','promise','court','execution','claim','settlement','writeoff','expense')),
 title text NOT NULL, status text NOT NULL DEFAULT 'draft', data jsonb NOT NULL DEFAULT '{}',
 occurred_on date NOT NULL DEFAULT CURRENT_DATE, due_on date, amount numeric(18,2) CHECK(amount>=0),
 version integer NOT NULL DEFAULT 1, created_by integer REFERENCES users(id),
 created_at timestamptz NOT NULL DEFAULT now(), updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX collection_records_case ON collection_records(case_id,kind);
CREATE TABLE collection_tasks (
 id bigserial PRIMARY KEY, case_id bigint NOT NULL REFERENCES collection_cases(id),
 record_id bigint REFERENCES collection_records(id), rule_key text,
 title text NOT NULL, due_on date NOT NULL, done boolean NOT NULL DEFAULT false,
 completed_at timestamptz, created_by integer REFERENCES users(id), created_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE(record_id,rule_key)
);
CREATE INDEX collection_tasks_due ON collection_tasks(due_on) WHERE NOT done;
CREATE TABLE collection_documents (
 id bigserial PRIMARY KEY, case_id bigint NOT NULL REFERENCES collection_cases(id),
 record_id bigint REFERENCES collection_records(id), name text NOT NULL, mime text NOT NULL,
 content bytea NOT NULL CHECK(octet_length(content)<=10485760), sha256 char(64) NOT NULL,
 metadata jsonb NOT NULL DEFAULT '{}', created_by integer REFERENCES users(id), created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE collection_audit (
 id bigserial PRIMARY KEY, case_id bigint REFERENCES collection_cases(id), user_id integer REFERENCES users(id),
 action text NOT NULL, before_data jsonb, after_data jsonb, created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE collection_bki_links (
 id bigserial PRIMARY KEY, record_id bigint NOT NULL REFERENCES collection_records(id),
 record_version integer NOT NULL, event_id bigint NOT NULL UNIQUE REFERENCES nbki_crm_events(id),
 created_at timestamptz NOT NULL DEFAULT now(), UNIQUE(record_id,record_version)
);
CREATE TABLE collection_work_calendar (
 day date PRIMARY KEY, is_working boolean NOT NULL, basis text NOT NULL
);
