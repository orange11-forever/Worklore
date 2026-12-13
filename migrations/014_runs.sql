ALTER TABLE tasks
    ADD COLUMN tools_used integer NOT NULL DEFAULT 0 CHECK (tools_used BETWEEN 0 AND 20),
    ADD COLUMN tool_limit integer NOT NULL DEFAULT 20 CHECK (tool_limit BETWEEN 0 AND 20),
    ADD COLUMN resume_state text CHECK (resume_state IN ('waiting','ready','blocked')),
    ADD COLUMN resume_reason text;

-- A preparation uses the same fencing and accounting as a worker attempt,
-- without a public handoff. Keep history after cancellation and reassignment.
CREATE TABLE task_runs (
    task_id uuid NOT NULL,
    org_id uuid NOT NULL,
    epoch bigint NOT NULL,
    attempt integer NOT NULL,
    executor_id uuid NOT NULL,
    handoff_id uuid,
    started_at timestamptz NOT NULL,
    ended_at timestamptz,
    outcome text,
    output_id uuid,
    PRIMARY KEY (task_id, epoch),
    FOREIGN KEY (task_id, org_id) REFERENCES tasks(id, org_id) ON DELETE CASCADE,
    FOREIGN KEY (executor_id, org_id) REFERENCES actors(id, org_id),
    FOREIGN KEY (handoff_id, task_id) REFERENCES handoffs(id, task_id) ON DELETE CASCADE
);

CREATE TABLE late_results (
    task_id uuid NOT NULL,
    epoch bigint NOT NULL,
    output_id uuid NOT NULL,
    received_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (task_id, epoch, output_id),
    FOREIGN KEY (task_id, epoch) REFERENCES task_runs(task_id, epoch) ON DELETE CASCADE
);

CREATE TABLE call_reservations (
    task_id uuid NOT NULL,
    epoch bigint NOT NULL,
    command_id uuid NOT NULL,
    action text NOT NULL CHECK (action IN ('model','personal_model','project_read','propose_change','run_checks')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (task_id, command_id),
    FOREIGN KEY (task_id, epoch) REFERENCES task_runs(task_id, epoch) ON DELETE CASCADE
);
