-- A new generation always has a new task id. A question survives plan edits
-- that keep that task, even if a different worker subsequently owns its lease.
CREATE TABLE goal_questions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    baseline_id uuid NOT NULL REFERENCES goal_scopes(baseline_id) ON DELETE CASCADE,
    task_id uuid NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    requester_id uuid NOT NULL REFERENCES actors(id),
    epoch bigint NOT NULL,
    check_id integer NOT NULL CHECK (check_id > 0),
    fact text NOT NULL,
    source_digest text NOT NULL,
    gap jsonb NOT NULL,
    status text NOT NULL CHECK (status IN ('peer','needs_human','resolved','change_scope','closed')),
    version integer NOT NULL DEFAULT 1,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (baseline_id,task_id,check_id,fact,source_digest)
);
CREATE INDEX goal_questions_by_task ON goal_questions(task_id,status);

CREATE TABLE goal_replies (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    question_id uuid NOT NULL REFERENCES goal_questions(id) ON DELETE CASCADE,
    round integer NOT NULL CHECK (round IN (1,2)),
    task_id uuid NOT NULL UNIQUE REFERENCES tasks(id) ON DELETE CASCADE,
    executor_id uuid NOT NULL REFERENCES actors(id),
    reply jsonb,
    answered_at timestamptz,
    UNIQUE (question_id,round),
    CHECK ((reply IS NULL) = (answered_at IS NULL))
);
CREATE TABLE goal_decisions (
    question_id uuid PRIMARY KEY REFERENCES goal_questions(id) ON DELETE CASCADE,
    actor_id uuid NOT NULL REFERENCES actors(id),
    grant_digest text NOT NULL,
    choice text CHECK (choice IN ('clarify','change_scope')),
    evidence_id uuid REFERENCES evidence_versions(id),
    decided_at timestamptz,
    CHECK ((choice IS NULL) = (decided_at IS NULL) AND (choice IS NULL) = (evidence_id IS NULL))
);
CREATE INDEX goal_open_decisions ON goal_decisions(actor_id) WHERE choice IS NULL;
