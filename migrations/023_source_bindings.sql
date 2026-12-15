-- Only the sync process knows the local path or GitHub credentials.
CREATE TABLE source_bindings (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL,
    project_id uuid NOT NULL UNIQUE,
    alias text NOT NULL,
    config_digest text NOT NULL,
    repository text,
    origins text[] NOT NULL,
    branch text NOT NULL,
    paths text[] NOT NULL,
    state text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending','approved','enabled')),
    status text NOT NULL DEFAULT 'empty' CHECK (status IN ('empty','ready','partial','stale')),
    version integer NOT NULL DEFAULT 1,
    snapshot_id uuid,
    synced_at timestamptz,
    UNIQUE (id,project_id,org_id),
    FOREIGN KEY (project_id,org_id) REFERENCES projects(id,org_id) ON DELETE CASCADE
);
CREATE UNIQUE INDEX source_repository_idx ON source_bindings(lower(repository));

CREATE TABLE source_readers (
    binding_id uuid NOT NULL,
    org_id uuid NOT NULL,
    project_id uuid NOT NULL,
    actor_id uuid NOT NULL,
    identity jsonb NOT NULL,
    PRIMARY KEY (binding_id,actor_id),
    FOREIGN KEY (binding_id,project_id,org_id) REFERENCES source_bindings(id,project_id,org_id) ON DELETE CASCADE,
    FOREIGN KEY (project_id,actor_id,org_id) REFERENCES project_members(project_id,actor_id,org_id) ON DELETE CASCADE
);

CREATE TABLE source_snapshots (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    binding_id uuid NOT NULL,
    project_id uuid NOT NULL,
    org_id uuid NOT NULL,
    binding_version integer NOT NULL,
    origin text NOT NULL CHECK (origin IN ('local','github')),
    commit_sha text NOT NULL,
    digest text NOT NULL,
    omitted text[] NOT NULL,
    captured_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (binding_id,binding_version,digest),
    UNIQUE (id,binding_id),
    UNIQUE (id,project_id,org_id),
    FOREIGN KEY (binding_id,project_id,org_id) REFERENCES source_bindings(id,project_id,org_id) ON DELETE CASCADE
);
ALTER TABLE source_bindings ADD FOREIGN KEY(snapshot_id,id)
    REFERENCES source_snapshots(id,binding_id) DEFERRABLE INITIALLY DEFERRED;

CREATE TABLE source_entries (
    snapshot_id uuid NOT NULL,
    project_id uuid NOT NULL,
    org_id uuid NOT NULL,
    evidence_id uuid NOT NULL,
    PRIMARY KEY (snapshot_id,evidence_id),
    FOREIGN KEY (snapshot_id,project_id,org_id) REFERENCES source_snapshots(id,project_id,org_id) ON DELETE CASCADE,
    FOREIGN KEY (evidence_id,project_id,org_id) REFERENCES evidence_versions(id,project_id,org_id)
);
