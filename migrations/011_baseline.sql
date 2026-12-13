-- A brief has one mutable revision counter and an append-only sequence of accepted versions.
CREATE TABLE briefs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL,
    project_id uuid NOT NULL,
    author_id uuid NOT NULL,
    title text NOT NULL CHECK (length(title) BETWEEN 1 AND 120),
    version integer NOT NULL DEFAULT 1,
    baseline_version integer NOT NULL DEFAULT 0,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (id, project_id, org_id),
    FOREIGN KEY (project_id, org_id) REFERENCES projects(id, org_id) ON DELETE CASCADE,
    FOREIGN KEY (author_id, org_id) REFERENCES actors(id, org_id)
);
CREATE INDEX briefs_project_idx ON briefs(project_id, created_at DESC);

-- An idempotency receipt reserves the request. This row records its actual outcome.
CREATE TABLE coordinator_runs (
    org_id uuid NOT NULL,
    command_id uuid NOT NULL,
    call_id uuid UNIQUE REFERENCES model_calls(id),
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','completed','blocked')),
    PRIMARY KEY (org_id,command_id),
    FOREIGN KEY (org_id,command_id) REFERENCES command_receipts(org_id,command_id) ON DELETE CASCADE
);

CREATE TABLE baseline_drafts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL,
    project_id uuid NOT NULL,
    brief_id uuid NOT NULL,
    revision integer NOT NULL,
    call_id uuid NOT NULL REFERENCES model_calls(id),
    source_ids uuid[] NOT NULL CHECK (cardinality(source_ids)>0),
    goal text NOT NULL,
    checks text[] NOT NULL CHECK (cardinality(checks)>0),
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (brief_id, revision),
    FOREIGN KEY (brief_id, project_id, org_id) REFERENCES briefs(id, project_id, org_id) ON DELETE CASCADE
);

CREATE TABLE baselines (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL,
    project_id uuid NOT NULL,
    brief_id uuid NOT NULL,
    version integer NOT NULL,
    draft_id uuid NOT NULL UNIQUE REFERENCES baseline_drafts(id),
    confirmed_by uuid NOT NULL,
    source_ids uuid[] NOT NULL,
    goal text NOT NULL,
    checks text[] NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (brief_id, version),
    UNIQUE (id, brief_id, project_id, org_id),
    FOREIGN KEY (brief_id, project_id, org_id) REFERENCES briefs(id, project_id, org_id) ON DELETE CASCADE,
    FOREIGN KEY (confirmed_by, org_id) REFERENCES actors(id, org_id)
);

CREATE TABLE brief_subscriptions (
    brief_id uuid NOT NULL REFERENCES briefs(id) ON DELETE CASCADE,
    membership_id uuid NOT NULL REFERENCES project_members(membership_id) ON DELETE CASCADE,
    PRIMARY KEY (brief_id, membership_id)
);
CREATE TABLE brief_events (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    brief_id uuid NOT NULL REFERENCES briefs(id) ON DELETE CASCADE,
    actor_id uuid NOT NULL REFERENCES actors(id),
    baseline_id uuid NOT NULL REFERENCES baselines(id) ON DELETE CASCADE,
    event text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
