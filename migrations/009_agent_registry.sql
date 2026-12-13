-- Keep all historical personal identities and grants. Pick one default by
-- ownership, preferring an enabled assistant, without interpreting its slug.
ALTER TABLE actors ADD COLUMN is_default_assistant boolean NOT NULL DEFAULT false
    CHECK (NOT is_default_assistant OR kind = 'personal');
CREATE UNIQUE INDEX actors_default_assistant_idx ON actors (org_id, owner_id)
    WHERE is_default_assistant;

UPDATE actors SET is_default_assistant = true WHERE id IN (
    SELECT DISTINCT ON (org_id, owner_id) id FROM actors
    WHERE kind = 'personal' ORDER BY org_id, owner_id, enabled DESC, id
);
INSERT INTO actors (org_id, kind, slug, display_name, owner_id, is_default_assistant)
SELECT m.org_id, 'personal', 'assistant-' || gen_random_uuid(), a.display_name || '的助理', a.id, true
FROM org_memberships m JOIN actors a ON a.org_id = m.org_id AND a.id = m.actor_id
WHERE m.status <> 'removed' AND NOT EXISTS (
    SELECT 1 FROM actors d WHERE d.org_id = m.org_id AND d.owner_id = m.actor_id AND d.is_default_assistant
);

-- The actor is the sole source of display name, enabled state and revision.
-- Project authorization stays in project_role_assignments. Only local model
-- aliases and bounded tool identifiers can be persisted here.
CREATE TABLE agent_configs (
    actor_id uuid PRIMARY KEY,
    org_id uuid NOT NULL,
    kind text GENERATED ALWAYS AS ('org_agent'::text) STORED,
    capabilities text[] NOT NULL CHECK (
        cardinality(capabilities) <= 3 AND array_position(capabilities, NULL) IS NULL
        AND capabilities <@ ARRAY['coordinator', 'engineering', 'testing']::text[]
    ),
    model_alias text NOT NULL DEFAULT 'default' CHECK (model_alias IN ('default', 'fast', 'reasoning')),
    tools text[] NOT NULL DEFAULT '{}' CHECK (
        cardinality(tools) <= 3 AND array_position(tools, NULL) IS NULL
        AND tools <@ ARRAY['project_read', 'propose_change', 'run_checks']::text[]
    ),
    FOREIGN KEY (actor_id, org_id, kind) REFERENCES actors(id, org_id, kind) ON DELETE CASCADE
);
CREATE INDEX agent_configs_org_idx ON agent_configs (org_id);

INSERT INTO agent_configs (actor_id, org_id, capabilities)
SELECT a.id, a.org_id, ARRAY(
    SELECT DISTINCT r.role FROM project_role_assignments r
    WHERE r.actor_id = a.id AND r.org_id = a.org_id ORDER BY r.role
) FROM actors a WHERE a.kind = 'org_agent';

-- Re-enabling an old disabled agent must require a fresh project assignment.
WITH revoked AS (
    DELETE FROM project_members m USING actors a
    WHERE m.actor_id = a.id AND m.org_id = a.org_id AND a.kind = 'org_agent' AND NOT a.enabled
    RETURNING m.project_id
)
UPDATE projects SET version = version + 1 WHERE id IN (SELECT project_id FROM revoked);
