-- Preserve the membership identity used by grants, previews and historical receipts.
ALTER TABLE project_members ADD UNIQUE (project_id, actor_id, org_id);

CREATE TABLE project_role_assignments (
    project_id uuid NOT NULL,
    actor_id uuid NOT NULL,
    org_id uuid NOT NULL,
    role text NOT NULL CHECK (role IN (
        'owner', 'technical', 'collaborator', 'reviewer', 'observer',
        'coordinator', 'engineering', 'testing'
    )),
    actor_kind text GENERATED ALWAYS AS (
        CASE WHEN role IN ('coordinator', 'engineering', 'testing') THEN 'org_agent' ELSE 'human' END
    ) STORED,
    PRIMARY KEY (project_id, actor_id, role),
    FOREIGN KEY (project_id, actor_id, org_id)
        REFERENCES project_members(project_id, actor_id, org_id) ON DELETE CASCADE,
    FOREIGN KEY (actor_id, org_id, actor_kind) REFERENCES actors(id, org_id, kind) ON DELETE CASCADE
);
CREATE INDEX project_assignments_actor_idx ON project_role_assignments (actor_id, project_id);

INSERT INTO project_role_assignments (project_id, actor_id, org_id, role)
SELECT project_id, actor_id, org_id, role FROM project_members;
ALTER TABLE project_members DROP COLUMN role;

ALTER TABLE projects ADD COLUMN frozen boolean NOT NULL DEFAULT false;
UPDATE projects p SET frozen = true, version = version + 1
WHERE NOT EXISTS (
    SELECT 1 FROM project_role_assignments r
    JOIN org_memberships m ON m.actor_id = r.actor_id AND m.org_id = r.org_id
    JOIN accounts c ON c.id = m.account_id
    JOIN actors a ON a.id = r.actor_id AND a.org_id = r.org_id
    WHERE r.project_id = p.id AND r.role = 'owner' AND m.status = 'active' AND c.enabled AND a.enabled
);
