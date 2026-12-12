CREATE TABLE private_drafts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL,
    owner_id uuid NOT NULL,
    version integer NOT NULL DEFAULT 1 CHECK (version > 0),
    goal text NOT NULL CHECK (length(goal) BETWEEN 1 AND 4000),
    checks text NOT NULL CHECK (length(checks) <= 4000),
    technical_agreement text NOT NULL CHECK (length(technical_agreement) <= 4000),
    private_note text NOT NULL CHECK (length(private_note) <= 4000),
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (id, org_id, owner_id),
    FOREIGN KEY (owner_id, org_id) REFERENCES actors(id, org_id) ON DELETE CASCADE
);

CREATE INDEX private_drafts_owner_idx ON private_drafts (org_id, owner_id, created_at DESC);

CREATE TABLE private_grants (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL,
    owner_id uuid NOT NULL,
    draft_id uuid NOT NULL,
    assistant_id uuid NOT NULL,
    project_id uuid NOT NULL,
    action text NOT NULL CHECK (action = 'draft.read'),
    purpose text NOT NULL CHECK (purpose = 'prepare_brief'),
    tool text NOT NULL CHECK (tool = 'personal_model'),
    fields text[] NOT NULL CHECK (cardinality(fields) BETWEEN 1 AND 3 AND array_position(fields, NULL) IS NULL
        AND fields <@ ARRAY['goal', 'checks', 'technical_agreement']::text[]),
    decision text NOT NULL CHECK (decision IN ('allow', 'deny')),
    call_limit integer NOT NULL CHECK (call_limit BETWEEN 1 AND 20),
    used_calls integer NOT NULL DEFAULT 0 CHECK (used_calls BETWEEN 0 AND call_limit),
    version integer NOT NULL DEFAULT 1 CHECK (version > 0),
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    expires_at timestamptz NOT NULL CHECK (expires_at > created_at),
    revoked_at timestamptz,
    FOREIGN KEY (draft_id, org_id, owner_id) REFERENCES private_drafts(id, org_id, owner_id) ON DELETE CASCADE,
    FOREIGN KEY (assistant_id, org_id) REFERENCES actors(id, org_id) ON DELETE CASCADE,
    FOREIGN KEY (project_id, org_id) REFERENCES projects(id, org_id) ON DELETE CASCADE
);

CREATE INDEX private_grants_scope_idx ON private_grants (draft_id, assistant_id, project_id);

CREATE FUNCTION revoke_departing_owner_grants() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    UPDATE private_grants SET revoked_at = clock_timestamp(), version = version + 1
    WHERE org_id = OLD.org_id AND project_id = OLD.project_id AND owner_id = OLD.actor_id
      AND revoked_at IS NULL;
    RETURN OLD;
END;
$$;

CREATE TRIGGER revoke_departing_owner_grants AFTER DELETE ON project_members
    FOR EACH ROW EXECUTE FUNCTION revoke_departing_owner_grants();

CREATE TABLE project_shares (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL,
    project_id uuid NOT NULL,
    owner_id uuid NOT NULL,
    source_draft_id uuid NOT NULL,
    source_version integer NOT NULL CHECK (source_version > 0),
    fields jsonb NOT NULL CHECK (
        jsonb_typeof(fields) = 'object' AND fields <> '{}'::jsonb
        AND fields - ARRAY['goal', 'checks', 'technical_agreement']::text[] = '{}'::jsonb
    ),
    created_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (project_id, org_id) REFERENCES projects(id, org_id) ON DELETE CASCADE
);

CREATE INDEX project_shares_project_idx ON project_shares (org_id, project_id, created_at DESC);

CREATE TABLE command_receipts (
    org_id uuid NOT NULL,
    command_id uuid NOT NULL,
    actor_id uuid NOT NULL,
    action text NOT NULL,
    input_digest text NOT NULL,
    result_id uuid NOT NULL,
    result_version integer NOT NULL CHECK (result_version > 0),
    authority jsonb NOT NULL,
    applied_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (org_id, command_id),
    FOREIGN KEY (actor_id, org_id) REFERENCES actors(id, org_id) ON DELETE CASCADE
);

CREATE TABLE private_denials (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL,
    actor_id uuid NOT NULL,
    action text NOT NULL,
    resource_id uuid,
    project_id uuid,
    reason text NOT NULL,
    denied_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (actor_id, org_id) REFERENCES actors(id, org_id) ON DELETE CASCADE
);
