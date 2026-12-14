-- Even an executor replaced before the first handoff belongs to the pilot roster.
CREATE TABLE task_assignees (
    org_id uuid NOT NULL,
    task_id uuid NOT NULL,
    actor_id uuid NOT NULL,
    PRIMARY KEY (task_id,actor_id),
    FOREIGN KEY (task_id,org_id) REFERENCES tasks(id,org_id) ON DELETE CASCADE,
    FOREIGN KEY (actor_id,org_id) REFERENCES actors(id,org_id)
);

INSERT INTO task_assignees
    SELECT org_id,id,executor_id FROM tasks WHERE baseline_id IS NOT NULL
    UNION SELECT org_id,task_id,target_id FROM handoffs
    UNION SELECT org_id,task_id,recipient_id FROM task_events
          WHERE event='reassigned' AND recipient_id IS NOT NULL;

CREATE FUNCTION retain_task_assignee() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    INSERT INTO task_assignees VALUES (NEW.org_id,NEW.id,NEW.executor_id)
        ON CONFLICT DO NOTHING;
    RETURN NEW;
END;
$$;

CREATE TRIGGER track_task_assignee AFTER INSERT OR UPDATE OF executor_id ON tasks
    FOR EACH ROW WHEN (NEW.baseline_id IS NOT NULL) EXECUTE FUNCTION retain_task_assignee();
