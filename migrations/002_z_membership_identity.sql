ALTER TABLE project_members
    ADD COLUMN membership_id uuid NOT NULL DEFAULT gen_random_uuid() UNIQUE;
