-- Existing seeded customer IDs stay unchanged; never infer an old customer's phone.
CREATE TABLE login_subject (
    phone_lookup text PRIMARY KEY,
    customer_id uuid UNIQUE REFERENCES customer,
    recovery_hold boolean NOT NULL DEFAULT false,
    challenge_id uuid UNIQUE,
    purpose text NOT NULL DEFAULT 'customer_login' CHECK (purpose='customer_login'),
    verifier text,
    expires_at timestamptz,
    failure_window timestamptz,
    failures integer NOT NULL DEFAULT 0 CHECK (failures >= 0),
    CHECK ((verifier IS NULL) = (expires_at IS NULL))
);

-- Rolling counters are shared by all sessions/workers, not reset by resend.
CREATE TABLE login_budget (
    bucket text PRIMARY KEY,
    window_start timestamptz NOT NULL,
    sends integer NOT NULL CHECK (sends >= 0)
);

-- Session lifecycle is independent of the eventual mobile/web identity provider.
CREATE TABLE customer_session (
    digest text PRIMARY KEY,
    customer_id uuid NOT NULL REFERENCES customer,
    issued_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL CHECK (expires_at > issued_at),
    revoked_at timestamptz
);
CREATE INDEX customer_session_active ON customer_session(customer_id) WHERE revoked_at IS NULL;

-- A flag can be cleared after review, but doing so must not resurrect old
-- challenges or sessions. There is no customer-facing recovery/grant route.
CREATE FUNCTION protect_login_binding() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.customer_id IS NOT NULL AND NEW.customer_id IS DISTINCT FROM OLD.customer_id THEN
        RAISE EXCEPTION 'customer binding is immutable' USING ERRCODE='23514';
    END IF;
    IF NEW.recovery_hold IS DISTINCT FROM OLD.recovery_hold THEN
        NEW.verifier := NULL;
        NEW.expires_at := NULL;
        UPDATE customer_session SET revoked_at=now()
        WHERE customer_id=OLD.customer_id AND revoked_at IS NULL;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER protect_login_binding BEFORE UPDATE OF recovery_hold,customer_id ON login_subject
    FOR EACH ROW EXECUTE FUNCTION protect_login_binding();

CREATE FUNCTION disable_customer_login() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    UPDATE login_subject SET verifier=NULL,expires_at=NULL
    WHERE customer_id IN (SELECT id FROM customer WHERE principal_id=NEW.id);
    UPDATE customer_session SET revoked_at=now() WHERE revoked_at IS NULL
        AND customer_id IN (SELECT id FROM customer WHERE principal_id=NEW.id);
    RETURN NEW;
END $$;
CREATE TRIGGER disable_customer_login AFTER UPDATE OF enabled ON principal
    FOR EACH ROW WHEN (OLD.enabled IS DISTINCT FROM NEW.enabled) EXECUTE FUNCTION disable_customer_login();
