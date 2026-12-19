-- Remote access is opt-in. Existing development mandates remain local or preview only.
ALTER TABLE development_jobs
    ADD COLUMN remote_options jsonb,
    ADD COLUMN feedback_id uuid,
    ADD COLUMN repair_origin uuid,
    ADD COLUMN repair_note text,
    ADD COLUMN shared_id uuid,
    ADD COLUMN next_sync timestamptz,
    ADD COLUMN sync_id uuid,
    ADD COLUMN sync_deadline timestamptz,
    ADD CONSTRAINT development_remote_options CHECK ((destination='github')=(remote_options IS NOT NULL)),
    ADD CONSTRAINT development_sync_lease CHECK ((sync_id IS NULL)=(sync_deadline IS NULL));
CREATE INDEX development_due_sync ON development_jobs(next_sync) WHERE next_sync IS NOT NULL;
ALTER TABLE development_reviews
    ADD COLUMN delivered_evidence jsonb,
    ADD COLUMN ref_started_at timestamptz,
    ADD COLUMN pr_started_at timestamptz;
CREATE UNIQUE INDEX development_remote_operation ON development_reviews((approval->>'operation'))
    WHERE approval->>'destination'='github';

CREATE TABLE development_feedback (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id uuid NOT NULL REFERENCES development_jobs(id) ON DELETE CASCADE,
    operation uuid NOT NULL,
    head_sha text NOT NULL CHECK(head_sha ~ '^[0-9a-f]{40}$'),
    payload jsonb NOT NULL,
    fingerprint text NOT NULL,
    observed_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    checked_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (job_id,id)
);
CREATE INDEX development_feedback_history ON development_feedback(job_id,observed_at);
ALTER TABLE development_jobs
    ADD FOREIGN KEY (id,feedback_id) REFERENCES development_feedback(job_id,id),
    ADD FOREIGN KEY (id,repair_origin) REFERENCES development_feedback(job_id,id),
    ADD FOREIGN KEY (id,shared_id) REFERENCES development_feedback(job_id,id);
