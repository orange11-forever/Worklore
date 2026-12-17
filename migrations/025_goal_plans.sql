CREATE TABLE goal_plans (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    baseline_id uuid NOT NULL REFERENCES goal_scopes(baseline_id) ON DELETE CASCADE,
    version integer NOT NULL CHECK (version > 0),
    parent_id uuid,
    is_current boolean NOT NULL DEFAULT true,
    reason text NOT NULL CHECK (btrim(reason) <> ''),
    call_id uuid NOT NULL REFERENCES model_calls(id),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    scope_digest text NOT NULL,
    UNIQUE (baseline_id, version),
    UNIQUE (baseline_id, id),
    CHECK ((version = 1) = (parent_id IS NULL)),
    FOREIGN KEY (baseline_id, parent_id) REFERENCES goal_plans(baseline_id, id)
);
CREATE UNIQUE INDEX goal_current_plan ON goal_plans(baseline_id) WHERE is_current;

CREATE TABLE goal_steps (
    plan_id uuid NOT NULL REFERENCES goal_plans(id) ON DELETE CASCADE,
    key text NOT NULL,
    purpose text NOT NULL,
    operation text NOT NULL CHECK (operation IN ('investigate','synthesize','challenge')),
    executor_id uuid NOT NULL REFERENCES actors(id),
    responsible_id uuid NOT NULL REFERENCES actors(id),
    source_ids uuid[] NOT NULL CHECK (cardinality(source_ids)>0),
    check_ids integer[] NOT NULL CHECK (cardinality(check_ids)>0),
    reason text NOT NULL,
    task_id uuid REFERENCES tasks(id),
    PRIMARY KEY (plan_id,key),
    UNIQUE (plan_id,task_id)
);
CREATE TABLE goal_edges (
    plan_id uuid NOT NULL,
    step_key text NOT NULL,
    requires_key text NOT NULL,
    PRIMARY KEY (plan_id,step_key,requires_key),
    CHECK (step_key <> requires_key),
    FOREIGN KEY (plan_id,step_key) REFERENCES goal_steps(plan_id,key) ON DELETE CASCADE,
    FOREIGN KEY (plan_id,requires_key) REFERENCES goal_steps(plan_id,key) ON DELETE CASCADE
);
