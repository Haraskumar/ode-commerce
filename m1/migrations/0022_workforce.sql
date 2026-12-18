-- No conversion of customer or fixture identities and no default workforce authority.
CREATE TABLE workforce_account (
    principal_id uuid PRIMARY KEY REFERENCES principal,
    login text NOT NULL UNIQUE CHECK (login ~ '^[a-z][a-z0-9._-]{2,63}$'),
    is_owner boolean NOT NULL DEFAULT false,
    suspended boolean NOT NULL DEFAULT false,
    invitation text UNIQUE, invite_until timestamptz,
    password_hash text, factor bytea, last_step bigint,
    CHECK ((invitation IS NULL) = (invite_until IS NULL)),
    CHECK (invitation IS NULL OR password_hash IS NULL),
    CHECK (factor IS NULL OR password_hash IS NOT NULL),
    CHECK ((factor IS NULL) = (last_step IS NULL))
);
CREATE UNIQUE INDEX workforce_bootstrap_once ON workforce_account(is_owner) WHERE is_owner;

CREATE TABLE workforce_session (
    digest text PRIMARY KEY, principal_id uuid NOT NULL REFERENCES workforce_account,
    enrolling boolean NOT NULL, issued_at timestamptz NOT NULL, seen_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL, revoked_at timestamptz,
    pending_factor bytea, pending_until timestamptz,
    CHECK (expires_at>issued_at AND seen_at>=issued_at),
    CHECK ((pending_factor IS NULL)=(pending_until IS NULL)),
    CHECK (NOT enrolling OR pending_factor IS NOT NULL OR revoked_at IS NOT NULL)
);
CREATE INDEX workforce_live ON workforce_session(principal_id) WHERE revoked_at IS NULL;
CREATE TRIGGER workforce_final_revocation BEFORE UPDATE OF revoked_at ON workforce_session
    FOR EACH ROW WHEN (OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS DISTINCT FROM OLD.revoked_at)
    EXECUTE FUNCTION preserve_session_revocation();

CREATE TABLE workforce_budget (
    bucket text PRIMARY KEY, started_at timestamptz NOT NULL, attempts integer NOT NULL CHECK(attempts>0)
);
-- The HTTP role cannot create administrative evidence, change grants or bootstrap.
CREATE TABLE workforce_admin_event (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), happened_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    actor_id uuid NOT NULL REFERENCES workforce_account, target_id uuid NOT NULL REFERENCES workforce_account,
    action text NOT NULL CHECK(action IN ('bootstrap','create','reinvite','grant','revoke','suspend')),
    reason text NOT NULL, grant_id uuid, role text, scope_id uuid,
    CHECK ((action='bootstrap')=(actor_id=target_id)),
    CHECK ((action IN ('grant','revoke'))=(grant_id IS NOT NULL AND role IS NOT NULL AND scope_id IS NOT NULL))
);
CREATE TABLE workforce_security_event (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), happened_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    principal_id uuid NOT NULL REFERENCES workforce_account,
    action text NOT NULL CHECK(action IN ('activation','confirmation','login','logout','logout_all',
                                          'password_change','replace_start','replace_confirm'))
);

-- Lock the enabled principal before its account and session. Authority changes and
-- authenticated operations serialize on the account, including command replays.
CREATE FUNCTION workforce_enabled(actor uuid) RETURNS boolean
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
    SELECT enabled FROM public.principal WHERE id=actor FOR SHARE
$$;
REVOKE ALL ON FUNCTION workforce_enabled(uuid) FROM PUBLIC;

CREATE FUNCTION workforce_revoke(target uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    PERFORM 1 FROM public.workforce_account WHERE principal_id=target FOR UPDATE;
    IF FOUND THEN
        UPDATE public.workforce_session SET revoked_at=clock_timestamp(),pending_factor=NULL,pending_until=NULL
            WHERE principal_id=target AND revoked_at IS NULL;
    END IF;
END $$;
REVOKE ALL ON FUNCTION workforce_revoke(uuid) FROM PUBLIC;

CREATE FUNCTION workforce_authority_changed() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    IF TG_TABLE_NAME='principal' THEN
        PERFORM public.workforce_revoke(NEW.id);
    ELSE
        IF TG_OP<>'INSERT' THEN PERFORM public.workforce_revoke(OLD.principal_id); END IF;
        IF TG_OP='INSERT' OR (TG_OP='UPDATE' AND NEW.principal_id<>OLD.principal_id) THEN
            PERFORM public.workforce_revoke(NEW.principal_id);
        END IF;
    END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER workforce_principal_change AFTER UPDATE OF enabled ON principal
    FOR EACH ROW WHEN (OLD.enabled IS DISTINCT FROM NEW.enabled) EXECUTE FUNCTION workforce_authority_changed();
CREATE TRIGGER workforce_account_change AFTER UPDATE OF password_hash,factor,suspended,is_owner,invitation ON workforce_account
    FOR EACH ROW EXECUTE FUNCTION workforce_authority_changed();
CREATE TRIGGER workforce_staff_change AFTER INSERT OR UPDATE OR DELETE ON staff_grant
    FOR EACH ROW EXECUTE FUNCTION workforce_authority_changed();
CREATE TRIGGER workforce_vendor_change AFTER INSERT OR UPDATE OR DELETE ON vendor_grant
    FOR EACH ROW EXECUTE FUNCTION workforce_authority_changed();
