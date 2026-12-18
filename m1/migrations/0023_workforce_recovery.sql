-- A request records a protective hold, never authorization to reset credentials.
-- No approval/resume transition exists until proofing and continuity are decided.
CREATE TABLE workforce_recovery (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    target_id uuid NOT NULL UNIQUE REFERENCES workforce_account,
    actor_id uuid NOT NULL REFERENCES workforce_account,
    reason text NOT NULL CHECK (reason IN ('lost_factor','forgotten_password')),
    requested_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    status text NOT NULL DEFAULT 'held' CHECK (status='held'),
    CHECK (target_id<>actor_id)
);
CREATE FUNCTION check_workforce_hold() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM workforce_account a JOIN principal p ON p.id=a.principal_id
                   WHERE a.principal_id=NEW.actor_id AND a.is_owner AND NOT a.suspended AND p.enabled)
       OR NOT EXISTS (SELECT FROM workforce_account a WHERE a.principal_id=NEW.target_id
                      AND NOT a.is_owner AND a.suspended AND a.invitation IS NULL)
       OR EXISTS (SELECT FROM staff_grant WHERE principal_id=NEW.target_id AND ended_at IS NULL)
       OR EXISTS (SELECT FROM vendor_grant WHERE principal_id=NEW.target_id AND ended_at IS NULL)
    THEN RAISE EXCEPTION 'unauthorized recovery hold' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER workforce_hold_guard BEFORE INSERT ON workforce_recovery
    FOR EACH ROW EXECUTE FUNCTION check_workforce_hold();
