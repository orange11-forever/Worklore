-- Only an invitation issued after the latest departure may start a new membership.
ALTER TABLE org_memberships
    ADD COLUMN removed_at timestamptz,
    ADD CHECK (removed_at IS NULL OR status = 'removed');
UPDATE org_memberships SET removed_at = statement_timestamp() WHERE status = 'removed';
CREATE INDEX org_memberships_departure_idx
    ON org_memberships (org_id, account_id, removed_at DESC) WHERE removed_at IS NOT NULL;
CREATE INDEX sessions_actor_idx ON sessions (actor_id) WHERE actor_id IS NOT NULL;
CREATE INDEX invitations_pending_issuer_idx
    ON invitations (org_id, issuer_actor_id) WHERE accepted_at IS NULL AND revoked_at IS NULL;

-- Service calls and HTTP commands share this history. For a transfer, the acting
-- owner becomes an admin and the target becomes owner in the same transaction.
CREATE TABLE membership_events (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL,
    operator_id uuid NOT NULL,
    operator_role text NOT NULL CHECK (operator_role IN ('owner', 'admin', 'member')),
    operator_version integer NOT NULL CHECK (operator_version > 0),
    membership_id uuid NOT NULL,
    account_id uuid NOT NULL,
    action text NOT NULL CHECK (action IN ('promote', 'demote', 'suspend', 'resume', 'remove', 'leave', 'transfer')),
    previous_role text NOT NULL CHECK (previous_role IN ('owner', 'admin', 'member')),
    previous_status text NOT NULL CHECK (previous_status IN ('active', 'suspended')),
    result_role text NOT NULL CHECK (result_role IN ('owner', 'admin', 'member')),
    result_status text NOT NULL CHECK (result_status IN ('active', 'suspended', 'removed')),
    result_version integer NOT NULL CHECK (result_version > 1),
    applied_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    UNIQUE (membership_id, result_version),
    FOREIGN KEY (operator_id, org_id) REFERENCES actors(id, org_id),
    FOREIGN KEY (membership_id, org_id, account_id) REFERENCES org_memberships(id, org_id, account_id)
);
