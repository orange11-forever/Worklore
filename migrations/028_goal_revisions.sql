CREATE TABLE goal_triggers (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    baseline_id uuid NOT NULL,
    plan_id uuid NOT NULL,
    task_id uuid NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    source_id uuid,
    keys text[] NOT NULL CHECK (cardinality(keys)>0),
    reason text NOT NULL CHECK (btrim(reason)<>''),
    fingerprint text NOT NULL,
    state text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending','applied','blocked','closed')),
    block_reason text,
    proposal_digest text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (baseline_id,plan_id,fingerprint),
    FOREIGN KEY (baseline_id,plan_id) REFERENCES goal_plans(baseline_id,id) ON DELETE CASCADE,
    FOREIGN KEY (baseline_id,source_id) REFERENCES goal_sources(baseline_id,evidence_id)
);
CREATE INDEX goal_pending_triggers ON goal_triggers(baseline_id,created_at) WHERE state='pending';

CREATE TABLE goal_plan_changes (
    plan_id uuid PRIMARY KEY REFERENCES goal_plans(id) ON DELETE CASCADE,
    trigger_id uuid NOT NULL UNIQUE REFERENCES goal_triggers(id) ON DELETE CASCADE,
    keep text[] NOT NULL,
    redo text[] NOT NULL,
    add_keys text[] NOT NULL,
    retire text[] NOT NULL,
    check_ids int[] NOT NULL,
    estimated_calls int NOT NULL CHECK (estimated_calls >= 0)
);
