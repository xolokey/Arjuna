-- 001: what the running application needs on top of db/schema.sql. Additive and re-runnable.
-- Each statement runs in autocommit (ALTER TYPE ... ADD VALUE cannot share a transaction with its use).
SET search_path TO orchestrator;

-- Tasks are also routed to the network operations desk.
ALTER TYPE staff_role ADD VALUE IF NOT EXISTS 'ops_control';

-- Simulation runs: "Reset simulation" starts a new run. Earlier incidents and the audit log are kept as
-- history (audit_log is append-only), but only the current run is loaded into the live application.
ALTER TABLE incidents   ADD COLUMN IF NOT EXISTS run_id INT NOT NULL DEFAULT 1;
ALTER TABLE work_orders ADD COLUMN IF NOT EXISTS run_id INT NOT NULL DEFAULT 1;
CREATE INDEX IF NOT EXISTS ix_incidents_run ON incidents(run_id);

-- Exact reload: the complete incident (all plan versions, options, impact) as the engine sees it.
-- The normalized plan tables are written as well, for reporting and integration.
ALTER TABLE incidents ADD COLUMN IF NOT EXISTS snapshot JSONB;

-- Idempotent retries of the write-behind queue (audit rows have no natural key).
ALTER TABLE audit_log ADD COLUMN IF NOT EXISTS client_uid UUID;
CREATE UNIQUE INDEX IF NOT EXISTS ux_audit_client_uid ON audit_log(client_uid);

-- Application metadata: ops date / seed / current run, and the orchestrator's engine state
-- (computed delay effects, AI message templates, recent feed events, simulation clock).
CREATE TABLE IF NOT EXISTS app_meta (
    key         TEXT PRIMARY KEY,
    value       JSONB,
    blob        BYTEA,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
