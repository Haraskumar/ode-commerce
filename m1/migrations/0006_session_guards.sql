-- An enabled-state change takes a principal row lock BEFORE its trigger
-- invalidates subjects and sessions. Take a conflicting share lock first.
-- The caller still has to check the current binding, hold, expiry and revocation.
CREATE FUNCTION m1_session_parent(token_digest text)
RETURNS TABLE(principal_id uuid, customer_id uuid)
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT p.id, c.id
    FROM public.customer_session s JOIN public.customer c ON c.id=s.customer_id
    JOIN public.principal p ON p.id=c.principal_id
    WHERE s.digest=token_digest AND s.revoked_at IS NULL AND p.enabled
    FOR SHARE OF p
$$;
REVOKE ALL ON FUNCTION m1_session_parent(text) FROM PUBLIC;

CREATE FUNCTION preserve_session_revocation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'session revocation is final' USING ERRCODE='23514',
        CONSTRAINT='session_revocation_final';
END $$;
CREATE TRIGGER session_revocation_final BEFORE UPDATE OF revoked_at ON customer_session
    FOR EACH ROW WHEN (OLD.revoked_at IS NOT NULL AND NEW.revoked_at IS DISTINCT FROM OLD.revoked_at)
    EXECUTE FUNCTION preserve_session_revocation();
