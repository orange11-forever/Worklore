-- The identifier changes even if a removed role is later granted again.
ALTER TABLE project_role_assignments ADD COLUMN grant_id uuid NOT NULL DEFAULT gen_random_uuid();
ALTER TABLE workflow_assignments ADD COLUMN coverage_version integer NOT NULL DEFAULT 1,
    ADD COLUMN review_version integer NOT NULL DEFAULT 1;

CREATE TABLE project_repositories (
    project_id uuid PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
    repository text NOT NULL,
    base_sha text NOT NULL,
    work_branch text NOT NULL DEFAULT 'wl-128-filter',
    target_branch text NOT NULL DEFAULT 'main',
    version integer NOT NULL DEFAULT 1
);

CREATE TABLE artifacts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    task_id uuid NOT NULL,
    org_id uuid NOT NULL,
    project_id uuid NOT NULL,
    baseline_id uuid NOT NULL REFERENCES baselines(id) ON DELETE CASCADE,
    author_id uuid NOT NULL,
    call_id uuid NOT NULL UNIQUE,
    kind text NOT NULL CHECK (kind IN ('implement','prepare_checks')),
    version integer NOT NULL,
    base_sha text NOT NULL,
    source text NOT NULL,
    mapping jsonb NOT NULL DEFAULT '{}',
    digest text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (task_id,version),
    FOREIGN KEY (task_id,org_id) REFERENCES tasks(id,org_id) ON DELETE CASCADE,
    FOREIGN KEY (call_id,org_id,project_id,author_id) REFERENCES model_calls(id,org_id,project_id,actor_id)
);

CREATE TABLE coverage_confirmations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    suite_id uuid NOT NULL REFERENCES artifacts(id) ON DELETE CASCADE,
    actor_id uuid NOT NULL REFERENCES actors(id),
    fingerprint text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (suite_id,fingerprint)
);

CREATE TABLE snapshots (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    baseline_id uuid NOT NULL REFERENCES baselines(id) ON DELETE CASCADE,
    patch_id uuid NOT NULL REFERENCES artifacts(id) ON DELETE CASCADE,
    suite_id uuid NOT NULL REFERENCES artifacts(id) ON DELETE CASCADE,
    base_sha text NOT NULL,
    commit_sha text NOT NULL,
    file_digests jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (patch_id,suite_id)
);
