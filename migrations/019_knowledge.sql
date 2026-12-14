ALTER TABLE briefs ADD COLUMN category text CHECK (length(category) BETWEEN 1 AND 60);
ALTER TABLE baselines ADD COLUMN knowledge_decisions jsonb NOT NULL DEFAULT '[]'
    CHECK (jsonb_typeof(knowledge_decisions) = 'array');

CREATE TABLE knowledge_proposals (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL,
    project_id uuid NOT NULL,
    source_brief_id uuid NOT NULL,
    source_baseline_id uuid NOT NULL,
    source_baseline_version integer NOT NULL,
    source_brief_title text NOT NULL,
    source_failed_report_id uuid NOT NULL UNIQUE REFERENCES verification_reports(id) ON DELETE CASCADE,
    source_report_id uuid NOT NULL UNIQUE REFERENCES verification_reports(id) ON DELETE CASCADE,
    category text NOT NULL CHECK (length(category) BETWEEN 1 AND 60),
    check_text text NOT NULL CHECK (length(check_text) BETWEEN 1 AND 2000),
    counterexample jsonb NOT NULL,
    verification jsonb NOT NULL,
    state text NOT NULL DEFAULT 'pending' CHECK (state IN ('pending','active','discarded','retracted')),
    version integer NOT NULL DEFAULT 1 CHECK (version > 0),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (id, project_id, org_id),
    FOREIGN KEY (source_baseline_id, source_brief_id, project_id, org_id)
        REFERENCES baselines(id, brief_id, project_id, org_id) ON DELETE CASCADE
);
CREATE INDEX knowledge_project_idx ON knowledge_proposals(project_id, category, state);

CREATE TABLE knowledge_revisions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    proposal_id uuid NOT NULL,
    org_id uuid NOT NULL,
    project_id uuid NOT NULL,
    number integer CHECK (number > 0),
    version integer NOT NULL CHECK (version > 1),
    category text NOT NULL CHECK (length(category) BETWEEN 1 AND 60),
    check_text text NOT NULL CHECK (length(check_text) BETWEEN 1 AND 2000),
    state text NOT NULL CHECK (state IN ('pending','active','discarded','retracted')),
    actor_id uuid NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (proposal_id, version),
    CHECK ((number IS NOT NULL) = (state = 'active')),
    FOREIGN KEY (proposal_id, project_id, org_id)
        REFERENCES knowledge_proposals(id, project_id, org_id) ON DELETE CASCADE,
    FOREIGN KEY (actor_id, org_id) REFERENCES actors(id, org_id)
);
CREATE UNIQUE INDEX knowledge_published_version_idx
    ON knowledge_revisions(proposal_id, number) WHERE number IS NOT NULL;
