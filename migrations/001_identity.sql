CREATE TABLE organizations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    slug text NOT NULL UNIQUE,
    name text NOT NULL
);

CREATE TABLE actors (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    kind text NOT NULL CHECK (kind IN ('human', 'personal', 'org_agent')),
    slug text NOT NULL,
    display_name text NOT NULL,
    owner_id uuid,
    owner_kind text GENERATED ALWAYS AS (CASE WHEN owner_id IS NOT NULL THEN 'human' END) STORED,
    password_hash text,
    is_admin boolean NOT NULL DEFAULT false,
    enabled boolean NOT NULL DEFAULT true,
    version integer NOT NULL DEFAULT 1 CHECK (version > 0),
    UNIQUE (org_id, slug),
    UNIQUE (id, org_id),
    UNIQUE (id, org_id, kind),
    FOREIGN KEY (owner_id, org_id, owner_kind) REFERENCES actors(id, org_id, kind),
    CHECK ((kind = 'personal') = (owner_id IS NOT NULL)),
    CHECK ((kind = 'human') = (password_hash IS NOT NULL)),
    CHECK (kind = 'human' OR NOT is_admin)
);

CREATE UNIQUE INDEX actors_human_login_idx ON actors (slug) WHERE kind = 'human';

CREATE TABLE projects (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    slug text NOT NULL,
    name text NOT NULL,
    tool_call_limit smallint NOT NULL DEFAULT 20 CHECK (tool_call_limit BETWEEN 0 AND 20),
    version integer NOT NULL DEFAULT 1 CHECK (version > 0),
    UNIQUE (org_id, slug),
    UNIQUE (id, org_id)
);

CREATE TABLE project_members (
    project_id uuid NOT NULL,
    actor_id uuid NOT NULL,
    org_id uuid NOT NULL,
    role text NOT NULL CHECK (role IN ('owner', 'technical', 'coordinator', 'engineering', 'testing')),
    PRIMARY KEY (project_id, actor_id),
    FOREIGN KEY (project_id, org_id) REFERENCES projects(id, org_id) ON DELETE CASCADE,
    FOREIGN KEY (actor_id, org_id) REFERENCES actors(id, org_id) ON DELETE CASCADE
);

CREATE INDEX project_members_actor_idx ON project_members (actor_id);

CREATE TABLE sessions (
    token_hash bytea PRIMARY KEY,
    actor_id uuid NOT NULL REFERENCES actors(id) ON DELETE CASCADE,
    csrf_token text NOT NULL,
    expires_at timestamptz NOT NULL
);

CREATE INDEX sessions_expires_idx ON sessions (expires_at);

CREATE TABLE identity_commands (
    org_id uuid NOT NULL,
    command_id uuid NOT NULL,
    actor_id uuid NOT NULL,
    action text NOT NULL,
    target_id uuid NOT NULL,
    input_digest text NOT NULL,
    result_version integer NOT NULL,
    applied_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (org_id, command_id),
    FOREIGN KEY (actor_id, org_id) REFERENCES actors(id, org_id) ON DELETE CASCADE
);
