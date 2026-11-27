-- 001: additions the orchestrator needs on top of the existing Supabase `public` schema.
-- Additive and re-runnable: nothing is dropped, renamed or rewritten.

-- Sign-in: scrypt hashes (filled from demo_password at start-up; demo_password can then be cleared).
ALTER TABLE public.users ADD COLUMN IF NOT EXISTS password_hash TEXT;
ALTER TABLE public.users ADD COLUMN IF NOT EXISTS last_login_at TIMESTAMPTZ;

-- Messages belong to an incident and carry the engine's id, offers, language and AI/rules source.
ALTER TABLE public.notifications ADD COLUMN IF NOT EXISTS incident_id BIGINT REFERENCES public.incidents(id);
ALTER TABLE public.notifications ADD COLUMN IF NOT EXISTS details JSONB;
ALTER TABLE public.notifications ADD COLUMN IF NOT EXISTS language VARCHAR(8);
ALTER TABLE public.notifications ADD COLUMN IF NOT EXISTS created_at TIMESTAMPTZ DEFAULT now();
CREATE INDEX IF NOT EXISTS ix_notifications_incident ON public.notifications(incident_id);

-- Simulation runs: only the current run is loaded as live; earlier runs (and pre-existing rows, NULL) are history.
ALTER TABLE public.incidents ADD COLUMN IF NOT EXISTS run_id INT;
CREATE INDEX IF NOT EXISTS ix_incidents_run ON public.incidents(run_id);

-- Coaches created by a recovery plan.
ALTER TABLE public.services ADD COLUMN IF NOT EXISTS created_by_incident_id BIGINT REFERENCES public.incidents(id);

-- Application metadata: current run, Reset baseline, orchestrator engine state.
CREATE TABLE IF NOT EXISTS public.app_meta (
    key         TEXT PRIMARY KEY,
    value       JSONB,
    blob        BYTEA,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
