-- Retain evidence of each provider attempt. Prompts, responses and credentials
-- belong neither here nor in the project activity feed.
CREATE TABLE model_calls (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL,
    project_id uuid NOT NULL,
    actor_id uuid NOT NULL,
    task_id uuid,
    role text NOT NULL,
    model_alias text NOT NULL CHECK (model_alias IN ('default', 'fast', 'reasoning')),
    input_refs text[] NOT NULL,
    call_id text,
    model text,
    elapsed_ms bigint CHECK (elapsed_ms >= 0),
    usage jsonb CHECK (jsonb_typeof(usage) = 'object'),
    simulated boolean NOT NULL DEFAULT false,
    status text NOT NULL CHECK (status IN ('completed', 'blocked')),
    reason text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    CHECK ((status = 'blocked') = (reason IS NOT NULL)),
    CHECK (status = 'blocked' OR (model IS NOT NULL AND call_id IS NOT NULL AND elapsed_ms IS NOT NULL)),
    UNIQUE (id, org_id),
    UNIQUE (id, org_id, project_id, actor_id),
    FOREIGN KEY (project_id, org_id) REFERENCES projects(id, org_id) ON DELETE CASCADE,
    FOREIGN KEY (actor_id, org_id) REFERENCES actors(id, org_id) ON DELETE CASCADE
);
CREATE INDEX model_calls_task_idx ON model_calls (org_id, task_id) WHERE task_id IS NOT NULL;

ALTER TABLE private_grants ADD UNIQUE (id, org_id, owner_id, project_id, assistant_id);

-- A read receipt can start at most one provider request. A missing call_log_id
-- means this command is already in flight, including across process restarts.
CREATE TABLE personal_runs (
    org_id uuid NOT NULL,
    command_id uuid NOT NULL,
    owner_id uuid NOT NULL,
    project_id uuid NOT NULL,
    assistant_id uuid NOT NULL,
    grant_id uuid NOT NULL,
    source_version integer NOT NULL CHECK (source_version > 0),
    task_id uuid,
    call_log_id uuid UNIQUE,
    draft_id uuid UNIQUE,
    started_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (org_id, command_id),
    FOREIGN KEY (org_id, command_id) REFERENCES command_receipts(org_id, command_id) ON DELETE CASCADE,
    FOREIGN KEY (grant_id, org_id, owner_id, project_id, assistant_id)
        REFERENCES private_grants(id, org_id, owner_id, project_id, assistant_id),
    FOREIGN KEY (call_log_id, org_id, project_id, assistant_id)
        REFERENCES model_calls(id, org_id, project_id, actor_id),
    FOREIGN KEY (draft_id, org_id, owner_id) REFERENCES private_drafts(id, org_id, owner_id),
    CHECK (draft_id IS NULL OR call_log_id IS NOT NULL)
);
CREATE INDEX personal_runs_grant_idx ON personal_runs (grant_id, started_at DESC);
