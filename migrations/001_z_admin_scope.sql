ALTER TABLE identity_commands
    ADD COLUMN authorization_role text,
    ADD COLUMN authorization_actor_version integer;

-- Preserve existing audit rows whose authorization snapshot was never captured.
ALTER TABLE identity_commands ADD CONSTRAINT identity_commands_authorization_snapshot
    CHECK (
        authorization_role IS NOT NULL
        AND authorization_role = 'organization_admin'
        AND authorization_actor_version IS NOT NULL
        AND authorization_actor_version > 0
    ) NOT VALID;
