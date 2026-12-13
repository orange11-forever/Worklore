-- Assignments belong to a particular accepted version. Membership changes
-- invalidate the assignment without erasing the original human identities.
CREATE TABLE workflow_assignments (
    baseline_id uuid PRIMARY KEY REFERENCES baselines(id) ON DELETE CASCADE,
    org_id uuid NOT NULL,
    coverage_owner uuid NOT NULL,
    reviewer uuid NOT NULL,
    technical_owner uuid NOT NULL,
    version integer NOT NULL DEFAULT 1,
    FOREIGN KEY (coverage_owner,org_id) REFERENCES actors(id,org_id),
    FOREIGN KEY (reviewer,org_id) REFERENCES actors(id,org_id),
    FOREIGN KEY (technical_owner,org_id) REFERENCES actors(id,org_id)
);
CREATE TABLE tasks (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL,
    project_id uuid NOT NULL,
    brief_id uuid,
    baseline_id uuid,
    resource_id uuid,
    kind text NOT NULL CHECK (kind IN ('personal','baseline','plan','implement','prepare_checks','verify','deliver','notes')),
    depends_on text[] NOT NULL DEFAULT '{}',
    executor_id uuid NOT NULL,
    responsible_id uuid NOT NULL,
    state text NOT NULL CHECK (state IN ('waiting','ready','offered','running','done','paused','cancelled','blocked','reassign','approved')),
    version integer NOT NULL DEFAULT 1,
    reason text,
    plan_call_id uuid REFERENCES model_calls(id),
    output_id uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (baseline_id,kind),
    CHECK (CASE WHEN kind = 'personal' THEN resource_id IS NOT NULL AND brief_id IS NULL AND baseline_id IS NULL
                WHEN kind IN ('baseline','plan','notes') THEN brief_id IS NOT NULL AND baseline_id IS NULL
                ELSE brief_id IS NOT NULL AND baseline_id IS NOT NULL END),
    FOREIGN KEY (project_id,org_id) REFERENCES projects(id,org_id) ON DELETE CASCADE,
    FOREIGN KEY (brief_id,project_id,org_id) REFERENCES briefs(id,project_id,org_id) ON DELETE CASCADE,
    FOREIGN KEY (baseline_id,brief_id,project_id,org_id) REFERENCES baselines(id,brief_id,project_id,org_id) ON DELETE CASCADE,
    FOREIGN KEY (executor_id,org_id) REFERENCES actors(id,org_id),
    FOREIGN KEY (responsible_id,org_id) REFERENCES actors(id,org_id)
);
CREATE INDEX tasks_queue_idx ON tasks(state,created_at);
CREATE INDEX tasks_brief_idx ON tasks(brief_id);
CREATE UNIQUE INDEX tasks_preparation_idx ON tasks(project_id,kind,COALESCE(brief_id,resource_id))
    WHERE baseline_id IS NULL;
CREATE TABLE task_comments (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    task_id uuid NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    actor_id uuid NOT NULL REFERENCES actors(id),
    body text NOT NULL CHECK (length(body) BETWEEN 1 AND 2000),
    created_at timestamptz NOT NULL DEFAULT now()
);
