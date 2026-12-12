ALTER TABLE accounts
    ADD COLUMN profile_version integer NOT NULL DEFAULT 1 CHECK (profile_version > 0);

-- Counts are shared by all application workers. Keys contain only digests.
CREATE TABLE credential_attempts (
    bucket bytea PRIMARY KEY,
    attempts integer NOT NULL DEFAULT 1 CHECK (attempts > 0),
    expires_at timestamptz NOT NULL DEFAULT (clock_timestamp() + interval '1 minute')
);
CREATE INDEX credential_attempts_expiry_idx ON credential_attempts (expires_at);

-- A registration has no account or organization until it succeeds.
CREATE TABLE registration_forms (
    command_id uuid PRIMARY KEY,
    session_hash bytea NOT NULL,
    expires_at timestamptz NOT NULL,
    input_digest bytea
);
CREATE INDEX registration_forms_expiry_idx ON registration_forms (expires_at);

CREATE TABLE profile_commands (
    account_id uuid NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    command_id uuid NOT NULL,
    action text NOT NULL CHECK (action IN ('profile', 'password', 'revoke')),
    input_digest bytea NOT NULL,
    applied_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    PRIMARY KEY (account_id, command_id)
);
