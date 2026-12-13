ALTER TABLE tasks
    ADD UNIQUE (id, org_id),
    ADD COLUMN epoch bigint NOT NULL DEFAULT 0 CHECK (epoch >= 0),
    ADD COLUMN attempt integer NOT NULL DEFAULT 0 CHECK (attempt >= 0),
    ADD COLUMN started_at timestamptz,
    ADD COLUMN lease_expires_at timestamptz;

-- Each offer is also a durable queue item. Redelivery addresses this same
-- handoff and version. Only the open handoff can issue another lease.
CREATE TABLE handoffs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL,
    task_id uuid NOT NULL,
    version integer NOT NULL,
    sender_id uuid NOT NULL,
    responsible_id uuid NOT NULL,
    target_id uuid NOT NULL,
    baseline_id uuid NOT NULL REFERENCES baselines(id) ON DELETE CASCADE,
    inputs uuid[] NOT NULL,
    tools text[] NOT NULL,
    remaining integer NOT NULL CHECK (remaining BETWEEN 0 AND 20),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    expires_at timestamptz NOT NULL DEFAULT clock_timestamp() + interval '5 minutes',
    claimed_at timestamptz,
    closed_at timestamptz,
    UNIQUE (task_id, version),
    UNIQUE (id, task_id),
    FOREIGN KEY (task_id, org_id) REFERENCES tasks(id, org_id) ON DELETE CASCADE,
    FOREIGN KEY (sender_id, org_id) REFERENCES actors(id, org_id),
    FOREIGN KEY (responsible_id, org_id) REFERENCES actors(id, org_id),
    FOREIGN KEY (target_id, org_id) REFERENCES actors(id, org_id)
);
CREATE UNIQUE INDEX handoffs_open_idx ON handoffs(task_id) WHERE closed_at IS NULL;
CREATE INDEX tasks_lease_idx ON tasks(lease_expires_at) WHERE state='running';

CREATE TABLE task_events (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    task_id uuid NOT NULL,
    org_id uuid NOT NULL,
    version integer NOT NULL,
    event text NOT NULL,
    actor_id uuid NOT NULL,
    recipient_id uuid,
    reason text,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    FOREIGN KEY (task_id, org_id) REFERENCES tasks(id, org_id) ON DELETE CASCADE,
    FOREIGN KEY (actor_id, org_id) REFERENCES actors(id, org_id),
    FOREIGN KEY (recipient_id, org_id) REFERENCES actors(id, org_id)
);
CREATE INDEX task_events_task_idx ON task_events(task_id, created_at);
CREATE INDEX task_events_recipient_idx ON task_events(recipient_id, created_at) WHERE recipient_id IS NOT NULL;
