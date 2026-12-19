-- A separate opt-in mandate never upgrades the read-only M6 scope in place.
CREATE TABLE development_jobs (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 org_id uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
 baseline_id uuid NOT NULL,
 plan_id uuid NOT NULL UNIQUE,
 FOREIGN KEY(baseline_id,plan_id) REFERENCES goal_plans(baseline_id,id) ON DELETE CASCADE,
 owner_id uuid NOT NULL REFERENCES actors(id),
 developer uuid NOT NULL REFERENCES actors(id),
 tester uuid NOT NULL REFERENCES actors(id),
 reviewer uuid NOT NULL REFERENCES actors(id),
 CHECK(developer<>tester),
 engine text NOT NULL CHECK(engine IN ('builtin','codex')),
 destination text NOT NULL CHECK(destination IN ('preview','local','github')),
 branch text NOT NULL,
 mandate text NOT NULL,
 state text NOT NULL,
 version integer NOT NULL DEFAULT 1,
 reason text NOT NULL DEFAULT '',
 attempt integer NOT NULL DEFAULT 0 CHECK(attempt BETWEEN 0 AND 2),
 code jsonb,
 suite jsonb,
 report jsonb,
 candidate text,
 parent_sha text,
 stamp bigint,
 approval jsonb,
 receipt jsonb,
 running uuid,
 deadline timestamptz,
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 updated_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX development_queue ON development_jobs(state,updated_at);
CREATE TABLE development_runs (
 id uuid PRIMARY KEY,
 job_id uuid NOT NULL REFERENCES development_jobs(id) ON DELETE CASCADE,
 actor_id uuid NOT NULL REFERENCES actors(id),
 stage text NOT NULL,
 attempt integer NOT NULL,
 engine text NOT NULL,
 call_id uuid REFERENCES model_calls(id),
 outcome text,
 elapsed_ms bigint,
 usage jsonb,
 evidence jsonb,
 started_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX development_audit ON development_runs(job_id,started_at);
CREATE TABLE development_reviews (
 id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
 job_id uuid NOT NULL REFERENCES development_jobs(id) ON DELETE CASCADE,
 version integer NOT NULL,
 approval jsonb NOT NULL,
 decision text,
 decided_at timestamptz,
 receipt jsonb,
 created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
 UNIQUE(job_id,version)
);
