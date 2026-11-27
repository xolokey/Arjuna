-- =============================================================================
-- AI Disruption Recovery & Asset Response Orchestrator — PostgreSQL schema
-- Target: PostgreSQL 14+.  Run:  psql -d <db> -f db/schema.sql
-- Re-runnable: drops and recreates everything inside schema "orchestrator".
-- =============================================================================
DROP SCHEMA IF EXISTS orchestrator CASCADE;
CREATE SCHEMA orchestrator;
SET search_path TO orchestrator;

-- ---------------------------------------------------------------------------
-- Enumerations
-- ---------------------------------------------------------------------------
CREATE TYPE transport_mode     AS ENUM ('flight', 'train', 'bus');
CREATE TYPE service_status     AS ENUM ('scheduled', 'delayed', 'cancelled', 'departed', 'arrived');
CREATE TYPE booking_status     AS ENUM ('confirmed', 'disrupted', 'reaccommodated', 'self_rebooked', 'cancelled');
CREATE TYPE staff_role         AS ENUM ('controller', 'captain', 'first_officer', 'cabin', 'driver', 'conductor',
                                        'technician', 'gate_agent', 'customer_service', 'ground_transport',
                                        'crew_scheduling', 'maintenance_control', 'hub_control', 'partner_desk',
                                        'rail_liaison');
CREATE TYPE language_code      AS ENUM ('en', 'es', 'fr', 'de', 'hi');
CREATE TYPE contact_channel    AS ENUM ('sms', 'email', 'app', 'ops_app');
CREATE TYPE asset_kind         AS ENUM ('runway', 'ils', 'signal', 'switch', 'jet_bridge', 'power');
CREATE TYPE asset_status       AS ENUM ('ok', 'degraded', 'failed', 'under_repair');
CREATE TYPE criticality        AS ENUM ('low', 'medium', 'high');
CREATE TYPE feed_kind          AS ENUM ('weather', 'asset_health', 'service_status');
CREATE TYPE incident_state     AS ENUM ('watch', 'verified', 'analyzed', 'awaiting_approval', 'executing',
                                        'monitoring', 'resolved', 'rejected', 'dismissed');
CREATE TYPE severity_level     AS ENUM ('P1', 'P2', 'P3', 'P4');
CREATE TYPE incident_event_role AS ENUM ('trigger', 'corroboration', 'update');
CREATE TYPE work_order_status  AS ENUM ('open', 'dispatched', 'in_progress', 'closed');
CREATE TYPE impact_cause       AS ENUM ('direct', 'knock_on');
CREATE TYPE pax_impact_reason  AS ENUM ('cancelled', 'missed_connection', 'delayed');
CREATE TYPE option_code        AS ENUM ('A', 'B', 'C', 'D');
CREATE TYPE action_type        AS ENUM ('rebook', 'reroute_partner', 'alt_mode_rail', 'bus_bridge', 'hold_service',
                                        'reserve_crew', 'cancel_service', 'hotel', 'meal_voucher',
                                        'dispatch_maintenance');
CREATE TYPE decision_type      AS ENUM ('approve', 'override', 'reject', 'request_reanalysis', 'resolve');
CREATE TYPE reasoning_source   AS ENUM ('rules', 'llm');
CREATE TYPE task_status        AS ENUM ('blocked', 'sent', 'acknowledged', 'done', 'escalated');
CREATE TYPE recipient_type     AS ENUM ('traveller', 'staff');
CREATE TYPE delivery_status    AS ENUM ('queued', 'delivered', 'failed');
CREATE TYPE offer_status       AS ENUM ('open', 'accepted', 'expired', 'unavailable');
CREATE TYPE resource_kind      AS ENUM ('hotel', 'coach', 'spare_part', 'voucher_stock');
CREATE TYPE entitlement_kind   AS ENUM ('hotel', 'meal_voucher', 'compensation', 'travel_credit');
CREATE TYPE entitlement_status AS ENUM ('issued', 'redeemed', 'cancelled');

-- Shared trigger to maintain updated_at.
CREATE FUNCTION touch_updated_at() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN NEW.updated_at := now(); RETURN NEW; END $$;

-- =============================================================================
-- 1. People and places
-- =============================================================================
CREATE TABLE users (
    id              BIGSERIAL PRIMARY KEY,
    email           TEXT NOT NULL UNIQUE,
    password_hash   TEXT,                           -- NULL for SSO-only accounts
    display_name    TEXT NOT NULL,
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_login_at   TIMESTAMPTZ
);

CREATE TABLE locations (
    code            VARCHAR(8) PRIMARY KEY,          -- LON, FRA, ...
    name            TEXT NOT NULL,
    latitude        NUMERIC(8,5) NOT NULL,
    longitude       NUMERIC(8,5) NOT NULL,
    has_airport     BOOLEAN NOT NULL DEFAULT FALSE,
    has_rail        BOOLEAN NOT NULL DEFAULT FALSE,
    is_hub          BOOLEAN NOT NULL DEFAULT FALSE,
    timezone        TEXT NOT NULL DEFAULT 'UTC'
);

-- Rail track segments (signal / switch faults block a segment, not a station).
CREATE TABLE segments (
    id              VARCHAR(16) PRIMARY KEY,         -- SEG-WC1
    from_location   VARCHAR(8) NOT NULL REFERENCES locations(code),
    to_location     VARCHAR(8) NOT NULL REFERENCES locations(code),
    name            TEXT
);

CREATE TABLE staff (
    id              VARCHAR(32) PRIMARY KEY,
    user_id         BIGINT UNIQUE REFERENCES users(id) ON DELETE SET NULL,
    full_name       TEXT NOT NULL,
    role            staff_role NOT NULL,
    base_location   VARCHAR(8) NOT NULL REFERENCES locations(code),
    phone           TEXT,
    email           TEXT,
    channel         contact_channel NOT NULL DEFAULT 'ops_app',
    is_active       BOOLEAN NOT NULL DEFAULT TRUE
);
CREATE INDEX ix_staff_role_base ON staff(role, base_location);

CREATE TABLE travel_parties (
    id              VARCHAR(32) PRIMARY KEY,
    label           TEXT
);

CREATE TABLE travellers (
    id              VARCHAR(32) PRIMARY KEY,
    user_id         BIGINT UNIQUE REFERENCES users(id) ON DELETE SET NULL,   -- optional login
    full_name       TEXT NOT NULL,
    language        language_code NOT NULL DEFAULT 'en',
    channel         contact_channel NOT NULL DEFAULT 'app',
    phone           TEXT,
    email           TEXT,
    tier            TEXT NOT NULL DEFAULT 'standard' CHECK (tier IN ('standard', 'premium')),
    prm             BOOLEAN NOT NULL DEFAULT FALSE,   -- reduced mobility
    unaccompanied_minor BOOLEAN NOT NULL DEFAULT FALSE,
    medical         BOOLEAN NOT NULL DEFAULT FALSE,
    party_id        VARCHAR(32) REFERENCES travel_parties(id) ON DELETE SET NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (phone IS NOT NULL OR email IS NOT NULL OR user_id IS NOT NULL)
);
CREATE INDEX ix_travellers_party ON travellers(party_id);

-- =============================================================================
-- 2. Operations
-- =============================================================================
CREATE TABLE vehicles (
    id              VARCHAR(32) PRIMARY KEY,         -- tail number / train unit / coach id
    mode            transport_mode NOT NULL,
    operator        VARCHAR(8) NOT NULL,             -- AX (own), PZ (partner), RL (rail), COACH
    model           TEXT,
    seats           INT NOT NULL CHECK (seats > 0),
    accessible      BOOLEAN NOT NULL DEFAULT TRUE,
    home_location   VARCHAR(8) REFERENCES locations(code)
);

CREATE TABLE services (
    id              VARCHAR(32) PRIMARY KEY,         -- AX101, RL2203, BUS-MANLON-1100
    mode            transport_mode NOT NULL,
    operator        VARCHAR(8) NOT NULL,
    vehicle_id      VARCHAR(32) REFERENCES vehicles(id),   -- rotation chain for knock-on delays
    origin          VARCHAR(8) NOT NULL REFERENCES locations(code),
    destination     VARCHAR(8) NOT NULL REFERENCES locations(code),
    sched_dep       TIMESTAMPTZ NOT NULL,
    sched_arr       TIMESTAMPTZ NOT NULL,
    est_dep         TIMESTAMPTZ NOT NULL,
    est_arr         TIMESTAMPTZ NOT NULL,
    capacity        INT NOT NULL CHECK (capacity >= 0),
    booked          INT NOT NULL DEFAULT 0,          -- maintained transactionally with booking_legs
    status          service_status NOT NULL DEFAULT 'scheduled',
    created_by_incident VARCHAR(32),                 -- set for coaches created by a recovery plan
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (origin <> destination),
    CHECK (sched_arr > sched_dep AND est_arr > est_dep),
    CHECK (booked >= 0 AND booked <= capacity)       -- no overbooking, enforced by the DB
);
CREATE INDEX ix_services_origin_dep ON services(origin, est_dep);
CREATE INDEX ix_services_dest_arr   ON services(destination, est_arr);
CREATE INDEX ix_services_vehicle    ON services(vehicle_id, sched_dep);
CREATE TRIGGER trg_services_touch BEFORE UPDATE ON services FOR EACH ROW EXECUTE FUNCTION touch_updated_at();

CREATE TABLE service_segments (
    service_id      VARCHAR(32) NOT NULL REFERENCES services(id) ON DELETE CASCADE,
    seq             SMALLINT NOT NULL,
    segment_id      VARCHAR(16) NOT NULL REFERENCES segments(id),
    PRIMARY KEY (service_id, seq)
);
CREATE INDEX ix_service_segments_segment ON service_segments(segment_id);

CREATE TABLE bookings (
    id              VARCHAR(32) PRIMARY KEY,
    traveller_id    VARCHAR(32) NOT NULL REFERENCES travellers(id),
    origin          VARCHAR(8) NOT NULL REFERENCES locations(code),
    destination     VARCHAR(8) NOT NULL REFERENCES locations(code),
    status          booking_status NOT NULL DEFAULT 'confirmed',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_bookings_traveller ON bookings(traveller_id);
CREATE TRIGGER trg_bookings_touch BEFORE UPDATE ON bookings FOR EACH ROW EXECUTE FUNCTION touch_updated_at();

-- Current itinerary. Superseded legs are kept (is_active = false) for history.
CREATE TABLE booking_legs (
    id              BIGSERIAL PRIMARY KEY,
    booking_id      VARCHAR(32) NOT NULL REFERENCES bookings(id) ON DELETE CASCADE,
    seq             SMALLINT NOT NULL,
    service_id      VARCHAR(32) NOT NULL REFERENCES services(id),
    is_active       BOOLEAN NOT NULL DEFAULT TRUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    replaced_at     TIMESTAMPTZ
);
CREATE UNIQUE INDEX ux_booking_legs_active ON booking_legs(booking_id, seq) WHERE is_active;
CREATE INDEX ix_booking_legs_service ON booking_legs(service_id) WHERE is_active;

-- Keep services.booked in sync with active legs (and let the CHECK reject overbooking).
CREATE FUNCTION sync_booked() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP IN ('INSERT', 'UPDATE') AND NEW.is_active THEN
        IF TG_OP = 'INSERT' OR NOT OLD.is_active OR OLD.service_id <> NEW.service_id THEN
            UPDATE services SET booked = booked + 1 WHERE id = NEW.service_id;
        END IF;
    END IF;
    IF TG_OP IN ('DELETE', 'UPDATE') AND OLD.is_active THEN
        IF TG_OP = 'DELETE' OR NOT NEW.is_active OR OLD.service_id <> NEW.service_id THEN
            UPDATE services SET booked = booked - 1 WHERE id = OLD.service_id;
        END IF;
    END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER trg_booking_legs_booked AFTER INSERT OR UPDATE OR DELETE ON booking_legs
    FOR EACH ROW EXECUTE FUNCTION sync_booked();

-- Crew duty periods: a crew works an ordered list of services.
CREATE TABLE crew_pairings (
    id              VARCHAR(48) PRIMARY KEY,
    mode            transport_mode NOT NULL,
    base_location   VARCHAR(8) NOT NULL REFERENCES locations(code),
    report_offset_min  SMALLINT NOT NULL DEFAULT 60,
    release_offset_min SMALLINT NOT NULL DEFAULT 30,
    max_duty_min    SMALLINT NOT NULL,               -- computed from transit_rules at rostering time
    duty_date       DATE NOT NULL
);

CREATE TABLE pairing_services (
    pairing_id      VARCHAR(48) NOT NULL REFERENCES crew_pairings(id) ON DELETE CASCADE,
    seq             SMALLINT NOT NULL,
    service_id      VARCHAR(32) NOT NULL REFERENCES services(id),
    PRIMARY KEY (pairing_id, seq),
    UNIQUE (pairing_id, service_id)
);
CREATE INDEX ix_pairing_services_service ON pairing_services(service_id);

CREATE TABLE pairing_members (
    pairing_id      VARCHAR(48) NOT NULL REFERENCES crew_pairings(id) ON DELETE CASCADE,
    staff_id        VARCHAR(32) NOT NULL REFERENCES staff(id),
    role            staff_role NOT NULL,
    from_service_id VARCHAR(32) REFERENCES services(id),   -- set when a reserve takes over mid-pairing
    PRIMARY KEY (pairing_id, staff_id)
);

CREATE TABLE reserve_roster (
    id              BIGSERIAL PRIMARY KEY,
    team_code       VARCHAR(32) NOT NULL,            -- RSV-LON-1
    staff_id        VARCHAR(32) NOT NULL REFERENCES staff(id),
    base_location   VARCHAR(8) NOT NULL REFERENCES locations(code),
    mode            transport_mode NOT NULL,
    available_from  TIMESTAMPTZ NOT NULL,
    available_to    TIMESTAMPTZ NOT NULL,
    called_out_incident VARCHAR(32),                 -- FK added after incidents exists
    called_out_at   TIMESTAMPTZ,
    CHECK (available_to > available_from)
);
CREATE INDEX ix_reserve_available ON reserve_roster(base_location, mode, available_from)
    WHERE called_out_incident IS NULL;

-- Recovery resources other than seats on services (seats = services.capacity - booked).
CREATE TABLE resources (
    id              VARCHAR(32) PRIMARY KEY,
    kind            resource_kind NOT NULL,
    location        VARCHAR(8) NOT NULL REFERENCES locations(code),
    name            TEXT NOT NULL,
    provider        TEXT,
    capacity        INT NOT NULL CHECK (capacity >= 0),       -- rooms, coaches, units
    in_use          INT NOT NULL DEFAULT 0,
    unit_cost       NUMERIC(10,2) NOT NULL DEFAULT 0,
    accessible      BOOLEAN NOT NULL DEFAULT FALSE,
    CHECK (in_use >= 0 AND in_use <= capacity)
);

-- Rules with scope + validity, e.g. MCT 45 at LON for flights; crew FDP formula inputs; cost ceilings.
CREATE TABLE transit_rules (
    id              BIGSERIAL PRIMARY KEY,
    rule_key        TEXT NOT NULL,                   -- mct_min, max_fdp_min, fdp_reduction_per_sector_min,
                                                     -- max_hold_min, max_flight_delay_min, cost_ceiling_eur ...
    mode            transport_mode,                  -- NULL = all modes
    location        VARCHAR(8) REFERENCES locations(code),   -- NULL = network-wide
    operator        VARCHAR(8),
    value_num       NUMERIC(12,2),
    value_json      JSONB,
    valid_from      DATE NOT NULL DEFAULT CURRENT_DATE,
    valid_to        DATE,
    description     TEXT
);
CREATE INDEX ix_transit_rules_key ON transit_rules(rule_key, mode, location);

-- =============================================================================
-- 3. Incidents and assets
-- =============================================================================
CREATE TABLE assets (
    id              VARCHAR(32) PRIMARY KEY,
    kind            asset_kind NOT NULL,
    location        VARCHAR(8) NOT NULL REFERENCES locations(code),
    segment_id      VARCHAR(16) REFERENCES segments(id),
    criticality     criticality NOT NULL DEFAULT 'medium',
    health          NUMERIC(4,3) NOT NULL DEFAULT 1 CHECK (health BETWEEN 0 AND 1),
    status          asset_status NOT NULL DEFAULT 'ok',
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TRIGGER trg_assets_touch BEFORE UPDATE ON assets FOR EACH ROW EXECUTE FUNCTION touch_updated_at();

CREATE TABLE asset_fault_history (
    id              BIGSERIAL PRIMARY KEY,
    asset_id        VARCHAR(32) NOT NULL REFERENCES assets(id) ON DELETE CASCADE,
    occurred_at     TIMESTAMPTZ NOT NULL,
    fault_code      TEXT,
    description     TEXT
);

CREATE TABLE feed_events (
    id              VARCHAR(32) PRIMARY KEY,
    kind            feed_kind NOT NULL,
    source          TEXT NOT NULL,                   -- open-meteo, scada, ops-status, field-team ...
    received_at     TIMESTAMPTZ NOT NULL,
    ingested_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    location        VARCHAR(8) REFERENCES locations(code),
    asset_id        VARCHAR(32) REFERENCES assets(id),
    service_id      VARCHAR(32) REFERENCES services(id),
    payload         JSONB NOT NULL                   -- full event (phenomenon, intensity, window, eta ...)
);
CREATE INDEX ix_feed_events_time  ON feed_events(received_at DESC);
CREATE INDEX ix_feed_events_asset ON feed_events(asset_id, received_at DESC);
CREATE INDEX ix_feed_events_loc   ON feed_events(location, received_at DESC);

CREATE TABLE incidents (
    id              VARCHAR(32) PRIMARY KEY,
    title           TEXT NOT NULL,
    state           incident_state NOT NULL,
    severity        severity_level NOT NULL,
    location        VARCHAR(8) REFERENCES locations(code),
    asset_id        VARCHAR(32) REFERENCES assets(id),
    segment_id      VARCHAR(16) REFERENCES segments(id),
    escalated       BOOLEAN NOT NULL DEFAULT FALSE,
    replan_pending  BOOLEAN NOT NULL DEFAULT FALSE,
    approved_plan_version INT,
    approved_option_id    VARCHAR(48),               -- FK added after recovery_options exists
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX ix_incidents_state ON incidents(state, severity);
CREATE TRIGGER trg_incidents_touch BEFORE UPDATE ON incidents FOR EACH ROW EXECUTE FUNCTION touch_updated_at();

ALTER TABLE reserve_roster ADD CONSTRAINT fk_reserve_incident
    FOREIGN KEY (called_out_incident) REFERENCES incidents(id);
ALTER TABLE services ADD CONSTRAINT fk_services_incident
    FOREIGN KEY (created_by_incident) REFERENCES incidents(id);

CREATE TABLE incident_events (
    incident_id     VARCHAR(32) NOT NULL REFERENCES incidents(id) ON DELETE CASCADE,
    event_id        VARCHAR(32) NOT NULL REFERENCES feed_events(id),
    role            incident_event_role NOT NULL,
    linked_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (incident_id, event_id)
);

CREATE TABLE work_orders (
    id              VARCHAR(32) PRIMARY KEY,
    incident_id     VARCHAR(32) REFERENCES incidents(id),
    asset_id        VARCHAR(32) NOT NULL REFERENCES assets(id),
    fault_code      TEXT NOT NULL,
    probable_cause  TEXT NOT NULL,
    recommended_team TEXT NOT NULL,
    parts           JSONB NOT NULL DEFAULT '[]',
    priority        severity_level NOT NULL,
    repair_p50_min  INT NOT NULL CHECK (repair_p50_min > 0),
    repair_p90_min  INT NOT NULL,
    repair_window_start TIMESTAMPTZ NOT NULL,
    repair_end_p50  TIMESTAMPTZ NOT NULL,
    repair_end_p90  TIMESTAMPTZ NOT NULL,
    confidence      NUMERIC(3,2) NOT NULL CHECK (confidence BETWEEN 0 AND 1),
    assigned_staff_id VARCHAR(32) REFERENCES staff(id),
    status          work_order_status NOT NULL DEFAULT 'open',
    reasoning_source reasoning_source NOT NULL DEFAULT 'rules',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    CHECK (repair_p90_min >= repair_p50_min)
);
CREATE INDEX ix_work_orders_asset ON work_orders(asset_id, status);
CREATE TRIGGER trg_work_orders_touch BEFORE UPDATE ON work_orders FOR EACH ROW EXECUTE FUNCTION touch_updated_at();

-- =============================================================================
-- 4. Impact and recovery (everything is versioned per plan)
-- =============================================================================
CREATE TABLE plan_versions (
    incident_id     VARCHAR(32) NOT NULL REFERENCES incidents(id) ON DELETE CASCADE,
    version         INT NOT NULL CHECK (version > 0),
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    trigger_event_ids JSONB NOT NULL DEFAULT '[]',
    assessment      JSONB NOT NULL,                  -- type, window, capacity factor, confidence, reasoning
    detection_confidence NUMERIC(3,2) NOT NULL,
    work_order_id   VARCHAR(32) REFERENCES work_orders(id),
    recommended_option_id VARCHAR(48),               -- FK added below
    recommendation_rationale TEXT NOT NULL,
    controller_note TEXT,
    diff_from_previous JSONB,
    PRIMARY KEY (incident_id, version)
);

CREATE TABLE impact_reports (
    incident_id     VARCHAR(32) NOT NULL,
    version         INT NOT NULL,
    summary         JSONB NOT NULL,                  -- counts, max/avg delay, priority breakdown
    narrative       TEXT NOT NULL,
    key_risks       JSONB NOT NULL DEFAULT '[]',
    narrative_source reasoning_source NOT NULL DEFAULT 'rules',
    PRIMARY KEY (incident_id, version),
    FOREIGN KEY (incident_id, version) REFERENCES plan_versions(incident_id, version) ON DELETE CASCADE
);

-- Snapshots as known at that version (do not join live values for history).
CREATE TABLE impact_services (
    incident_id     VARCHAR(32) NOT NULL,
    version         INT NOT NULL,
    service_id      VARCHAR(32) NOT NULL REFERENCES services(id),
    sched_dep       TIMESTAMPTZ NOT NULL,
    new_dep         TIMESTAMPTZ,
    new_arr         TIMESTAMPTZ,
    delay_min       INT NOT NULL DEFAULT 0,
    cancelled       BOOLEAN NOT NULL,
    cause           impact_cause NOT NULL,
    pax_count       INT NOT NULL,
    PRIMARY KEY (incident_id, version, service_id),
    FOREIGN KEY (incident_id, version) REFERENCES plan_versions(incident_id, version) ON DELETE CASCADE
);

CREATE TABLE impact_bookings (
    incident_id     VARCHAR(32) NOT NULL,
    version         INT NOT NULL,
    booking_id      VARCHAR(32) NOT NULL REFERENCES bookings(id),
    traveller_id    VARCHAR(32) NOT NULL REFERENCES travellers(id),
    reason          pax_impact_reason NOT NULL,
    affected_service_id VARCHAR(32) NOT NULL REFERENCES services(id),
    priority_reasons JSONB NOT NULL DEFAULT '[]',
    est_arrival_delay_min INT,                       -- NULL = stranded until re-accommodated
    PRIMARY KEY (incident_id, version, booking_id),
    FOREIGN KEY (incident_id, version) REFERENCES plan_versions(incident_id, version) ON DELETE CASCADE
);
CREATE INDEX ix_impact_bookings_reason ON impact_bookings(incident_id, version, reason);
CREATE INDEX ix_impact_bookings_traveller ON impact_bookings(traveller_id);

CREATE TABLE impact_crew (
    incident_id     VARCHAR(32) NOT NULL,
    version         INT NOT NULL,
    pairing_id      VARCHAR(48) NOT NULL REFERENCES crew_pairings(id),
    duty_min_planned INT NOT NULL,
    duty_min_new    INT NOT NULL,
    max_duty_min    INT NOT NULL,
    breach          BOOLEAN NOT NULL,
    breach_service_id VARCHAR(32) REFERENCES services(id),
    PRIMARY KEY (incident_id, version, pairing_id),
    FOREIGN KEY (incident_id, version) REFERENCES plan_versions(incident_id, version) ON DELETE CASCADE
);

CREATE TABLE recovery_options (
    id              VARCHAR(48) PRIMARY KEY,
    incident_id     VARCHAR(32) NOT NULL,
    version         INT NOT NULL,
    code            option_code NOT NULL,
    name            TEXT NOT NULL,
    strategy        TEXT NOT NULL,
    rank            SMALLINT NOT NULL,
    utility         NUMERIC(7,2) NOT NULL,
    metrics         JSONB NOT NULL,                  -- pax counts, delays, cost, crew, violations, feasibility
    total_cost      NUMERIC(12,2) NOT NULL,
    confidence_total      NUMERIC(3,2) NOT NULL CHECK (confidence_total BETWEEN 0 AND 1),
    confidence_detection  NUMERIC(3,2) NOT NULL,
    confidence_feasibility NUMERIC(3,2) NOT NULL,
    confidence_estimate   NUMERIC(3,2) NOT NULL,
    confidence_model      NUMERIC(3,2) NOT NULL,
    constraint_violations INT NOT NULL DEFAULT 0,
    pros            JSONB NOT NULL DEFAULT '[]',
    cons            JSONB NOT NULL DEFAULT '[]',
    explanation     TEXT NOT NULL,
    explanation_source reasoning_source NOT NULL DEFAULT 'rules',
    UNIQUE (incident_id, version, code),
    FOREIGN KEY (incident_id, version) REFERENCES plan_versions(incident_id, version) ON DELETE CASCADE
);

ALTER TABLE plan_versions ADD CONSTRAINT fk_plan_recommended
    FOREIGN KEY (recommended_option_id) REFERENCES recovery_options(id) DEFERRABLE INITIALLY DEFERRED;
ALTER TABLE incidents ADD CONSTRAINT fk_incident_approved_option
    FOREIGN KEY (approved_option_id) REFERENCES recovery_options(id);

CREATE TABLE plan_actions (
    id              VARCHAR(32) PRIMARY KEY,
    option_id       VARCHAR(48) NOT NULL REFERENCES recovery_options(id) ON DELETE CASCADE,
    seq             SMALLINT NOT NULL,
    type            action_type NOT NULL,
    description     TEXT NOT NULL,
    assignee_role   staff_role NOT NULL,
    station         VARCHAR(8) REFERENCES locations(code),
    service_id      VARCHAR(32) REFERENCES services(id),        -- hold / cancel target
    cost            NUMERIC(12,2) NOT NULL DEFAULT 0,
    params          JSONB NOT NULL DEFAULT '{}',                 -- bus spec, hold minutes, reserve team ...
    UNIQUE (option_id, seq)
);
CREATE INDEX ix_plan_actions_option ON plan_actions(option_id);

-- Per-traveller assignment inside an action (the rows that get executed).
CREATE TABLE action_bookings (
    action_id       VARCHAR(32) NOT NULL REFERENCES plan_actions(id) ON DELETE CASCADE,
    booking_id      VARCHAR(32) NOT NULL REFERENCES bookings(id),
    from_service_id VARCHAR(32) REFERENCES services(id),        -- disrupted leg replaced from here
    new_service_ids JSONB NOT NULL DEFAULT '[]',                 -- ordered replacement legs
    executed_at     TIMESTAMPTZ,
    execution_result TEXT,                                       -- moved / failed_resolved_live / hotel
    PRIMARY KEY (action_id, booking_id)
);
CREATE INDEX ix_action_bookings_booking ON action_bookings(booking_id);

CREATE TABLE decisions (
    id              BIGSERIAL PRIMARY KEY,
    incident_id     VARCHAR(32) NOT NULL,
    version         INT NOT NULL,
    type            decision_type NOT NULL,
    controller_id   VARCHAR(32) NOT NULL REFERENCES staff(id),
    option_id       VARCHAR(48) REFERENCES recovery_options(id),
    excluded_action_ids JSONB NOT NULL DEFAULT '[]',
    reason          TEXT,
    decided_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    FOREIGN KEY (incident_id, version) REFERENCES plan_versions(incident_id, version),
    CHECK (type NOT IN ('override', 'reject') OR reason IS NOT NULL),
    CHECK (type NOT IN ('approve', 'override') OR option_id IS NOT NULL)
);
CREATE INDEX ix_decisions_incident ON decisions(incident_id, decided_at);

-- Append-only: updates and deletes are blocked by trigger.
CREATE TABLE audit_log (
    id              BIGSERIAL PRIMARY KEY,
    at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    incident_id     VARCHAR(32) REFERENCES incidents(id),
    actor           TEXT NOT NULL,                   -- system | agent:<name> | controller:<id> | staff:<id> | traveller:<id>
    action          TEXT NOT NULL,
    entity_type     TEXT,
    entity_id       TEXT,
    details         JSONB NOT NULL DEFAULT '{}'
);
CREATE INDEX ix_audit_incident ON audit_log(incident_id, id);

CREATE FUNCTION audit_log_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN RAISE EXCEPTION 'audit_log is append-only'; END $$;
CREATE TRIGGER trg_audit_immutable BEFORE UPDATE OR DELETE ON audit_log
    FOR EACH ROW EXECUTE FUNCTION audit_log_immutable();

-- =============================================================================
-- 5. Execution
-- =============================================================================
CREATE TABLE tasks (
    id              VARCHAR(32) PRIMARY KEY,
    incident_id     VARCHAR(32) NOT NULL REFERENCES incidents(id),
    version         INT NOT NULL,
    action_id       VARCHAR(32) REFERENCES plan_actions(id),
    role            staff_role NOT NULL,
    station         VARCHAR(8) REFERENCES locations(code),
    assigned_staff_id VARCHAR(32) REFERENCES staff(id),          -- NULL until someone picks it up
    title           TEXT NOT NULL,
    detail          TEXT NOT NULL,
    stage           SMALLINT NOT NULL CHECK (stage BETWEEN 1 AND 3),   -- 1 ops, 2 resources, 3 customer
    status          task_status NOT NULL DEFAULT 'blocked',
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    sent_at         TIMESTAMPTZ,
    acknowledged_at TIMESTAMPTZ,
    done_at         TIMESTAMPTZ,
    escalated_at    TIMESTAMPTZ
);
CREATE INDEX ix_tasks_queue ON tasks(role, station, status);
CREATE INDEX ix_tasks_incident ON tasks(incident_id, stage);

CREATE TABLE task_dependencies (
    task_id         VARCHAR(32) NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    depends_on_task_id VARCHAR(32) NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    PRIMARY KEY (task_id, depends_on_task_id),
    CHECK (task_id <> depends_on_task_id)
);

CREATE TABLE notifications (
    id              VARCHAR(32) PRIMARY KEY,
    incident_id     VARCHAR(32) REFERENCES incidents(id),
    recipient_type  recipient_type NOT NULL,
    traveller_id    VARCHAR(32) REFERENCES travellers(id),
    staff_id        VARCHAR(32) REFERENCES staff(id),
    recipient_role  TEXT,                             -- e.g. ground_transport@MAN when no individual yet
    channel         contact_channel NOT NULL,
    language        language_code NOT NULL DEFAULT 'en',
    subject         TEXT NOT NULL,
    body            TEXT NOT NULL,
    content_source  reasoning_source NOT NULL DEFAULT 'rules',
    delivery_status delivery_status NOT NULL DEFAULT 'queued',
    attempts        SMALLINT NOT NULL DEFAULT 0,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    delivered_at    TIMESTAMPTZ,
    read_at         TIMESTAMPTZ,
    CHECK ((recipient_type = 'traveller' AND traveller_id IS NOT NULL)
        OR (recipient_type = 'staff' AND (staff_id IS NOT NULL OR recipient_role IS NOT NULL)))
);
CREATE INDEX ix_notifications_traveller ON notifications(traveller_id, created_at DESC);
CREATE INDEX ix_notifications_staff ON notifications(staff_id, created_at DESC);
CREATE INDEX ix_notifications_incident ON notifications(incident_id, recipient_type);

CREATE TABLE rebooking_offers (
    id              VARCHAR(32) PRIMARY KEY,
    incident_id     VARCHAR(32) NOT NULL REFERENCES incidents(id),
    booking_id      VARCHAR(32) NOT NULL REFERENCES bookings(id),
    traveller_id    VARCHAR(32) NOT NULL REFERENCES travellers(id),
    notification_id VARCHAR(32) REFERENCES notifications(id),
    keep_service_ids JSONB NOT NULL DEFAULT '[]',     -- legs before the disruption point
    offered_service_ids JSONB NOT NULL,               -- ordered replacement legs
    summary         TEXT NOT NULL,
    est_arrival     TIMESTAMPTZ NOT NULL,
    is_assigned     BOOLEAN NOT NULL DEFAULT FALSE,   -- the option the plan already booked
    status          offer_status NOT NULL DEFAULT 'open',
    expires_at      TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    accepted_at     TIMESTAMPTZ
);
CREATE INDEX ix_offers_traveller ON rebooking_offers(traveller_id, status);
-- At most one accepted offer per booking per incident.
CREATE UNIQUE INDEX ux_offers_one_accepted ON rebooking_offers(incident_id, booking_id) WHERE status = 'accepted';

CREATE TABLE entitlements (
    id              BIGSERIAL PRIMARY KEY,
    incident_id     VARCHAR(32) REFERENCES incidents(id),
    traveller_id    VARCHAR(32) NOT NULL REFERENCES travellers(id),
    booking_id      VARCHAR(32) REFERENCES bookings(id),
    kind            entitlement_kind NOT NULL,
    amount_eur      NUMERIC(10,2) NOT NULL DEFAULT 0 CHECK (amount_eur >= 0),
    resource_id     VARCHAR(32) REFERENCES resources(id),      -- hotel / voucher stock used
    code            TEXT UNIQUE,                                 -- voucher code shown to traveller
    status          entitlement_status NOT NULL DEFAULT 'issued',
    issued_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    redeemed_at     TIMESTAMPTZ
);
CREATE INDEX ix_entitlements_traveller ON entitlements(traveller_id);

-- =============================================================================
-- Convenience views
-- =============================================================================
CREATE VIEW v_service_availability AS
SELECT s.id, s.mode, s.operator, s.origin, s.destination, s.est_dep, s.est_arr, s.status,
       s.capacity, s.booked, GREATEST(s.capacity - s.booked, 0) AS seats_free,
       (s.est_arr - s.sched_arr) AS arrival_delay
FROM services s;

CREATE VIEW v_open_incidents AS
SELECT i.*, pv.version AS current_version, ir.summary AS impact_summary
FROM incidents i
LEFT JOIN LATERAL (SELECT version FROM plan_versions p WHERE p.incident_id = i.id
                   ORDER BY version DESC LIMIT 1) pv ON TRUE
LEFT JOIN impact_reports ir ON ir.incident_id = i.id AND ir.version = pv.version
WHERE i.state NOT IN ('resolved', 'rejected', 'dismissed');

CREATE VIEW v_staff_task_queue AS
SELECT t.*, i.title AS incident_title, i.severity
FROM tasks t JOIN incidents i ON i.id = t.incident_id
WHERE t.status IN ('sent', 'acknowledged', 'escalated');

-- =============================================================================
-- Reference data: default transit rules
-- =============================================================================
INSERT INTO transit_rules (rule_key, mode, value_num, description) VALUES
    ('mct_min',                       'flight', 45,   'Minimum connection time at hubs'),
    ('mct_min',                       'train',  20,   'Minimum connection time rail-rail'),
    ('max_fdp_min',                   'flight', 780,  'Max flight duty period (2 sectors)'),
    ('fdp_reduction_per_sector_min',  'flight', 30,   'FDP reduction per sector beyond two'),
    ('min_fdp_min',                   'flight', 540,  'FDP floor'),
    ('max_duty_min',                  'train',  600,  'Max rail crew shift'),
    ('max_flight_delay_min',          'flight', 180,  'Cancel instead of delay beyond this (ground stop policy)'),
    ('max_train_delay_min',           'train',  90,   'Terminate train if blocked longer'),
    ('max_hold_min',                  NULL,     30,   'Max hold of an outbound service for connections'),
    ('coach_mobilise_min',            'bus',    60,   'Lead time to dispatch a coach'),
    ('max_coach_road_min',            'bus',    420,  'Longest acceptable coach substitution'),
    ('cost_ceiling_eur',              NULL,     750000, 'Plans above this need duty manager sign-off');
