-- Persist why a task stopped separately from the human-readable explanation.
ALTER TABLE tasks ADD COLUMN stop_code text;
