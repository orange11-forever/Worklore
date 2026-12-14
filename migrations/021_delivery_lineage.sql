-- Persist the expected PR before pushing a replacement. A crash must not
-- turn an update of an existing pull request into a new creation intent.
ALTER TABLE deliveries ADD COLUMN expected_pr_number integer CHECK (expected_pr_number > 0);

-- A pre-migration write without a final receipt has no durable PR expectation.
-- Keep it visible for manual review instead of assuming creation is safe.
UPDATE deliveries SET status='needs_review', reason='升级前的推送需要核对原 PR 和工作分支'
 WHERE status IN ('pending','pushed','unknown') AND push_started_at IS NOT NULL
   AND pr_number IS NULL;
