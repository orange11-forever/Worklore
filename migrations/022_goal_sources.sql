-- A goal uses the existing draft/baseline version counters, but a separate evidence namespace.
ALTER TABLE briefs ADD COLUMN workflow text NOT NULL DEFAULT 'wl128'
    CHECK (workflow IN ('wl128','project'));

CREATE TABLE evidence_versions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL,
    project_id uuid NOT NULL,
    kind text NOT NULL CHECK (kind IN ('instruction','share','file','issue','decision')),
    resource text NOT NULL,
    revision text NOT NULL,
    digest text NOT NULL CHECK (digest ~ '^[a-f0-9]{64}$'),
    body text NOT NULL,
    captured_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (id, project_id, org_id),
    UNIQUE (org_id,project_id,kind,resource,revision,digest),
    FOREIGN KEY (project_id,org_id) REFERENCES projects(id,org_id) ON DELETE CASCADE
);

CREATE TABLE goal_scopes (
    baseline_id uuid PRIMARY KEY,
    brief_id uuid NOT NULL,
    project_id uuid NOT NULL,
    org_id uuid NOT NULL,
    policy jsonb NOT NULL,
    scope_digest text NOT NULL,
    model_limit integer NOT NULL CHECK (model_limit BETWEEN 1 AND 48),
    UNIQUE (baseline_id,project_id,org_id),
    FOREIGN KEY (baseline_id,brief_id,project_id,org_id)
        REFERENCES baselines(id,brief_id,project_id,org_id) ON DELETE CASCADE
);

CREATE TABLE goal_sources (
    baseline_id uuid NOT NULL,
    project_id uuid NOT NULL,
    org_id uuid NOT NULL,
    position integer NOT NULL CHECK (position >= 1),
    evidence_id uuid NOT NULL,
    PRIMARY KEY (baseline_id, position),
    UNIQUE (baseline_id, evidence_id),
    FOREIGN KEY (baseline_id,project_id,org_id)
        REFERENCES goal_scopes(baseline_id,project_id,org_id) ON DELETE CASCADE,
    FOREIGN KEY (evidence_id,project_id,org_id)
        REFERENCES evidence_versions(id,project_id,org_id)
);
