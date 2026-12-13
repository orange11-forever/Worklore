-- Keep the verified input, the coordinator's text and the human's decision separate.
ALTER TABLE tasks ADD UNIQUE (id,org_id,project_id);
ALTER TABLE verification_reports ADD UNIQUE (id,task_id);

CREATE TABLE delivery_notes (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL,
    project_id uuid NOT NULL,
    report_id uuid NOT NULL,
    verify_id uuid NOT NULL,
    version integer NOT NULL CHECK (version > 0),
    requester_id uuid NOT NULL,
    coordinator_id uuid NOT NULL,
    call_id uuid NOT NULL UNIQUE,
    summary text NOT NULL CHECK (length(btrim(summary)) BETWEEN 1 AND 8000),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (report_id,version),
    UNIQUE (report_id,version,org_id,project_id),
    FOREIGN KEY (verify_id,org_id,project_id) REFERENCES tasks(id,org_id,project_id) ON DELETE CASCADE,
    FOREIGN KEY (report_id,verify_id) REFERENCES verification_reports(id,task_id) ON DELETE CASCADE,
    FOREIGN KEY (requester_id,org_id) REFERENCES actors(id,org_id),
    FOREIGN KEY (call_id,org_id,project_id,coordinator_id) REFERENCES model_calls(id,org_id,project_id,actor_id)
);

CREATE TABLE review_requests (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL,
    project_id uuid NOT NULL,
    report_id uuid NOT NULL,
    notes_version integer NOT NULL,
    reviewer_id uuid NOT NULL,
    review_version integer NOT NULL,
    delivery_version integer NOT NULL,
    scope jsonb NOT NULL,
    people jsonb NOT NULL,
    fingerprint text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (report_id,notes_version),
    UNIQUE (id,reviewer_id,fingerprint),
    FOREIGN KEY (report_id,notes_version,org_id,project_id)
        REFERENCES delivery_notes(report_id,version,org_id,project_id) ON DELETE CASCADE,
    FOREIGN KEY (reviewer_id,org_id) REFERENCES actors(id,org_id)
);
CREATE INDEX review_recipient_idx ON review_requests(org_id,reviewer_id,created_at);

CREATE TABLE review_decisions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    review_id uuid NOT NULL UNIQUE,
    reviewer_id uuid NOT NULL,
    fingerprint text NOT NULL,
    decision text NOT NULL CHECK (decision IN ('approve','return','reject')),
    reason text NOT NULL CHECK (length(reason)<=2000 AND (decision='approve' OR length(btrim(reason))>0)),
    checklist_version integer NOT NULL,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (review_id,reviewer_id,fingerprint)
        REFERENCES review_requests(id,reviewer_id,fingerprint) ON DELETE CASCADE
);
