-- db.migrate stages Python-normalized usernames in this transaction before 003.
CREATE TABLE accounts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    login text NOT NULL,
    login_key text NOT NULL UNIQUE CHECK (login_key <> ''),
    password_hash text NOT NULL,
    display_name text NOT NULL,
    enabled boolean NOT NULL DEFAULT true,
    credential_version integer NOT NULL DEFAULT 1 CHECK (credential_version > 0)
);

CREATE TABLE org_memberships (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    org_id uuid NOT NULL REFERENCES organizations(id) ON DELETE CASCADE,
    account_id uuid NOT NULL REFERENCES accounts(id),
    actor_id uuid NOT NULL UNIQUE,
    actor_kind text GENERATED ALWAYS AS ('human'::text) STORED,
    role text NOT NULL CHECK (role IN ('owner', 'admin', 'member')),
    status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'suspended', 'removed')),
    version integer NOT NULL DEFAULT 1 CHECK (version > 0),
    FOREIGN KEY (actor_id, org_id, actor_kind) REFERENCES actors(id, org_id, kind) ON DELETE CASCADE,
    UNIQUE (actor_id, account_id),
    UNIQUE (id, org_id, account_id)
);

-- A suspended membership can be restored, but an invitation cannot bypass it.
CREATE UNIQUE INDEX org_memberships_current_idx
    ON org_memberships (account_id, org_id) WHERE status <> 'removed';
CREATE INDEX org_memberships_org_idx ON org_memberships (org_id, status);

INSERT INTO accounts (id, login, login_key, password_hash, display_name, enabled)
SELECT k.account_id, k.login, k.login_key, a.password_hash, a.display_name, a.enabled
FROM pg_temp.legacy_login_keys k JOIN actors a ON a.id = k.actor_id;

INSERT INTO org_memberships (org_id, account_id, actor_id, role, status)
SELECT a.org_id, k.account_id, a.id,
       CASE WHEN a.is_admin AND a.enabled THEN 'owner' WHEN a.is_admin THEN 'admin' ELSE 'member' END,
       CASE WHEN a.enabled THEN 'active' ELSE 'suspended' END
FROM pg_temp.legacy_login_keys k JOIN actors a ON a.id = k.actor_id;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM actors a
        LEFT JOIN org_memberships m ON m.actor_id = a.id AND m.org_id = a.org_id
        LEFT JOIN accounts c ON c.id = m.account_id
        WHERE a.kind = 'human' AND
              (c.id IS NULL OR c.password_hash IS DISTINCT FROM a.password_hash
               OR c.enabled <> a.enabled OR c.display_name <> a.display_name)
    ) OR EXISTS (
        SELECT o.id FROM organizations o LEFT JOIN org_memberships m
          ON m.org_id = o.id AND m.role = 'owner' AND m.status = 'active'
        GROUP BY o.id HAVING count(m.id) <> 1
    ) THEN
        RAISE EXCEPTION '账号或组织所有者回填校验失败';
    END IF;
END;
$$;

DELETE FROM sessions;
ALTER TABLE sessions
    DROP CONSTRAINT sessions_actor_id_fkey,
    ALTER COLUMN actor_id DROP NOT NULL,
    ADD COLUMN account_id uuid NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
    ADD COLUMN context_version integer NOT NULL DEFAULT 1 CHECK (context_version > 0),
    ADD FOREIGN KEY (actor_id, account_id) REFERENCES org_memberships(actor_id, account_id)
        ON DELETE SET NULL (actor_id);
CREATE INDEX sessions_account_idx ON sessions (account_id);

DROP INDEX actors_human_login_idx;
ALTER TABLE actors DROP COLUMN password_hash, DROP COLUMN is_admin;

-- Historical audit rows retain the exact pre-upgrade snapshot (possibly NULL).
ALTER TABLE identity_commands
    DROP CONSTRAINT identity_commands_authorization_snapshot,
    ADD COLUMN authorization_membership_version integer,
    ADD CONSTRAINT identity_commands_authorization_snapshot CHECK (
        authorization_role IS NOT NULL AND authorization_role IN ('owner', 'admin')
        AND authorization_actor_version IS NOT NULL AND authorization_actor_version > 0
        AND authorization_membership_version IS NOT NULL AND authorization_membership_version > 0
    ) NOT VALID;
