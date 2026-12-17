-- Legacy jobs remain unique by kind. Project jobs are unique by node and generation.
ALTER TABLE tasks DROP CONSTRAINT tasks_kind_check,
    DROP CONSTRAINT tasks_baseline_id_kind_key,
    ADD CONSTRAINT tasks_kind_check CHECK (
        kind IN ('personal','baseline','plan','implement','prepare_checks','verify','deliver','notes','goal_step')),
    ADD CONSTRAINT goal_dependencies CHECK (kind <> 'goal_step' OR cardinality(depends_on)=0),
    ADD UNIQUE(id,baseline_id);
CREATE UNIQUE INDEX tasks_legacy_kind ON tasks(baseline_id,kind) WHERE kind <> 'goal_step';

CREATE FUNCTION verify_task_workflow() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF (NEW.kind='goal_step') IS DISTINCT FROM EXISTS (
        SELECT 1 FROM briefs WHERE id=NEW.brief_id AND workflow='project'
    ) THEN
        RAISE EXCEPTION 'Task kind does not match workflow' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END;
$$;
CREATE TRIGGER guard_task_workflow BEFORE INSERT OR UPDATE OF kind,brief_id,baseline_id ON tasks
    FOR EACH ROW EXECUTE FUNCTION verify_task_workflow();

CREATE TABLE goal_executions (
    task_id uuid PRIMARY KEY,
    baseline_id uuid NOT NULL REFERENCES goal_scopes(baseline_id) ON DELETE CASCADE,
    key text NOT NULL,
    generation integer NOT NULL CHECK (generation > 0),
    operation text NOT NULL CHECK (operation IN ('investigate','synthesize','challenge','reply','replan')),
    source_ids uuid[] NOT NULL,
    check_ids integer[] NOT NULL,
    input_digest text,
    internal_id uuid,
    created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE(baseline_id,key,generation),
    CHECK ((operation IN ('reply','replan')) = (internal_id IS NOT NULL)),
    FOREIGN KEY(task_id,baseline_id) REFERENCES tasks(id,baseline_id) ON DELETE CASCADE
);
CREATE INDEX goal_execution_links ON goal_executions(internal_id) WHERE internal_id IS NOT NULL;

CREATE TABLE goal_findings (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    task_id uuid NOT NULL UNIQUE REFERENCES goal_executions(task_id) ON DELETE CASCADE,
    call_id uuid UNIQUE REFERENCES model_calls(id),
    summary text NOT NULL,
    refs uuid[] NOT NULL CHECK (cardinality(refs)>0),
    check_ids integer[] NOT NULL CHECK (cardinality(check_ids)>0),
    gaps jsonb NOT NULL DEFAULT '[]',
    verdict text NOT NULL CHECK (verdict IN ('observed','verified','returned')),
    created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE TABLE goal_step_calls (
    operation_id uuid PRIMARY KEY REFERENCES goal_request_calls(operation_id) ON DELETE CASCADE,
    task_id uuid NOT NULL REFERENCES goal_executions(task_id) ON DELETE CASCADE,
    epoch bigint NOT NULL,
    FOREIGN KEY(task_id,epoch) REFERENCES task_runs(task_id,epoch)
);
CREATE INDEX goal_step_call_lookup ON goal_step_calls(task_id);
