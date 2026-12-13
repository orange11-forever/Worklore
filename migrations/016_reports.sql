ALTER TABLE tasks ADD COLUMN repair_count integer NOT NULL DEFAULT 0 CHECK (repair_count BETWEEN 0 AND 2);

CREATE TABLE verification_reports (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    task_id uuid NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    snapshot_id uuid NOT NULL REFERENCES snapshots(id) ON DELETE CASCADE,
    baseline_id uuid NOT NULL REFERENCES baselines(id) ON DELETE CASCADE,
    tester_id uuid NOT NULL REFERENCES actors(id),
    call_id uuid NOT NULL UNIQUE REFERENCES model_calls(id),
    round integer NOT NULL CHECK (round > 0),
    evidence_key text NOT NULL,
    command_digest text NOT NULL,
    image_id text NOT NULL,
    check_version text NOT NULL,
    results jsonb NOT NULL,
    passed integer NOT NULL CHECK (passed BETWEEN 0 AND 4),
    tests_passed boolean NOT NULL,
    success boolean GENERATED ALWAYS AS (passed=4 AND tests_passed) STORED,
    raw_log text NOT NULL,
    explanation text NOT NULL,
    steps text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (task_id,round)
);
CREATE TABLE report_routes (
    report_id uuid PRIMARY KEY REFERENCES verification_reports(id) ON DELETE CASCADE,
    state text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
