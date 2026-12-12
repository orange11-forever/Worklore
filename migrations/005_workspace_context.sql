-- Account-scoped operations can start without a selected organization.
CREATE TABLE workspace_commands (
    account_id uuid NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    command_id uuid NOT NULL,
    action text NOT NULL CHECK (action IN ('create_org', 'accept_invite')),
    input_digest text NOT NULL,
    result_id uuid NOT NULL,
    applied_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (account_id, command_id)
);
