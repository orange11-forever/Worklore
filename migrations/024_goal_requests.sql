CREATE TABLE goal_requests (
    id uuid PRIMARY KEY,
    org_id uuid NOT NULL,
    project_id uuid NOT NULL,
    actor_id uuid NOT NULL,
    agent_id uuid NOT NULL,
    command_id uuid NOT NULL,
    brief_id uuid,
    mode text NOT NULL CHECK (mode IN ('ask','propose')),
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','completed','blocked')),
    version integer NOT NULL,
    authority jsonb NOT NULL,
    source_ids uuid[] NOT NULL,
    started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE(org_id,command_id),
    UNIQUE(id,project_id,org_id),
    CHECK ((mode='ask') = (brief_id IS NULL)),
    FOREIGN KEY(project_id,org_id) REFERENCES projects(id,org_id) ON DELETE CASCADE,
    FOREIGN KEY(brief_id,project_id,org_id) REFERENCES briefs(id,project_id,org_id) ON DELETE CASCADE,
    FOREIGN KEY(org_id,command_id) REFERENCES command_receipts(org_id,command_id),
    FOREIGN KEY(actor_id,org_id) REFERENCES actors(id,org_id),
    FOREIGN KEY(agent_id,org_id) REFERENCES actors(id,org_id)
);

CREATE TABLE goal_usage (
    brief_id uuid PRIMARY KEY REFERENCES briefs(id) ON DELETE CASCADE,
    reserved integer NOT NULL DEFAULT 0 CHECK (reserved >= 0),
    used integer NOT NULL DEFAULT 0 CHECK (used >= 0),
    model_limit integer NOT NULL DEFAULT 48 CHECK (model_limit BETWEEN 1 AND 48),
    auto_changes integer NOT NULL DEFAULT 0 CHECK (auto_changes BETWEEN 0 AND 3),
    CHECK (reserved + used <= model_limit)
);
CREATE TABLE goal_request_calls (
    operation_id uuid PRIMARY KEY,
    request_id uuid REFERENCES goal_requests(id) ON DELETE CASCADE,
    brief_id uuid REFERENCES goal_usage(brief_id) ON DELETE CASCADE,
    log_id uuid UNIQUE REFERENCES model_calls(id),
    CHECK (request_id IS NOT NULL OR brief_id IS NOT NULL)
);

-- Only proposed goals are durable. Answers to private project questions are never stored.
CREATE TABLE goal_proposals (
    draft_id uuid PRIMARY KEY REFERENCES baseline_drafts(id) ON DELETE CASCADE,
    request_id uuid NOT NULL UNIQUE REFERENCES goal_requests(id) ON DELETE CASCADE,
    result jsonb NOT NULL
);
