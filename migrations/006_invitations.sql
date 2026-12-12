CREATE TABLE invitations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    issuer_actor_id uuid NOT NULL,
    target_account_id uuid REFERENCES accounts(id),
    token_hash bytea NOT NULL UNIQUE CHECK (octet_length(token_hash) = 32),
    created_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL CHECK (expires_at > created_at),
    version integer NOT NULL DEFAULT 1 CHECK (version > 0),
    accepted_at timestamptz,
    accepted_by_account_id uuid,
    accepted_membership_id uuid,
    revoked_at timestamptz,
    revoked_by_actor_id uuid,
    FOREIGN KEY (issuer_actor_id, org_id) REFERENCES actors(id, org_id),
    FOREIGN KEY (revoked_by_actor_id, org_id) REFERENCES actors(id, org_id),
    FOREIGN KEY (accepted_membership_id, org_id, accepted_by_account_id)
        REFERENCES org_memberships(id, org_id, account_id),
    CHECK ((accepted_at IS NULL) = (accepted_membership_id IS NULL)),
    CHECK ((accepted_at IS NULL) = (accepted_by_account_id IS NULL)),
    CHECK ((revoked_at IS NULL) = (revoked_by_actor_id IS NULL)),
    CHECK (accepted_at IS NULL OR revoked_at IS NULL),
    CHECK (target_account_id IS NULL OR target_account_id = accepted_by_account_id),
    CHECK (accepted_at >= created_at AND accepted_at < expires_at),
    CHECK (revoked_at >= created_at AND revoked_at < expires_at)
);

CREATE INDEX invitations_history_idx ON invitations (org_id, created_at DESC, id);
