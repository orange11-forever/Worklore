-- Intent is durable before either network write. A nullable receipt is not success.
ALTER TABLE review_requests ADD UNIQUE (id,org_id,project_id);
ALTER TABLE review_decisions ADD UNIQUE (id,review_id);
CREATE TABLE deliveries (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL,
    project_id uuid NOT NULL,
    task_id uuid NOT NULL,
    review_id uuid NOT NULL,
    decision_id uuid NOT NULL UNIQUE,
    repository text NOT NULL,
    work_branch text NOT NULL,
    target_branch text NOT NULL,
    base_sha text NOT NULL,
    commit_sha text NOT NULL,
    simulated boolean NOT NULL,
    status text NOT NULL DEFAULT 'pending'
        CHECK (status IN ('pending','pushed','unknown','needs_review','delivered','cancelled')),
    reason text NOT NULL DEFAULT '',
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    push_started_at timestamptz,
    pushed_at timestamptz,
    pr_started_at timestamptz,
    pr_number integer CHECK (pr_number > 0),
    pr_url text,
    delivered_at timestamptz,
    CHECK (work_branch <> target_branch),
    CHECK ((pr_url IS NULL) = (pr_number IS NULL)),
    CHECK (pr_started_at IS NULL OR pushed_at IS NOT NULL),
    CHECK (status <> 'delivered' OR (pr_number IS NOT NULL AND pushed_at IS NOT NULL)),
    CHECK ((status = 'delivered') = (delivered_at IS NOT NULL)),
    FOREIGN KEY (task_id,org_id,project_id) REFERENCES tasks(id,org_id,project_id) ON DELETE CASCADE,
    FOREIGN KEY (review_id,org_id,project_id) REFERENCES review_requests(id,org_id,project_id) ON DELETE CASCADE,
    FOREIGN KEY (decision_id,review_id) REFERENCES review_decisions(id,review_id) ON DELETE CASCADE
);
CREATE INDEX deliveries_project_idx ON deliveries(org_id,project_id,created_at);
-- Reserve each real repository for one project even while it is running a local rework trial.
CREATE TABLE repository_bindings (
    project_id uuid PRIMARY KEY,
    org_id uuid NOT NULL,
    repository text NOT NULL,
    FOREIGN KEY (project_id,org_id) REFERENCES projects(id,org_id) ON DELETE CASCADE
);
CREATE UNIQUE INDEX repository_binding_unique ON repository_bindings(lower(repository));
