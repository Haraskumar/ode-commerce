-- Outside public: checkout's existing public read grants must not expose owner evidence.
CREATE SCHEMA ode_setup;
CREATE TABLE ode_setup.event (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    happened_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    actor_id uuid NOT NULL REFERENCES public.workforce_account,
    site_id uuid NOT NULL REFERENCES public.site,
    action text NOT NULL CHECK (action IN ('area','slot','shop','sku','offer','stock')),
    reason text NOT NULL, target_id uuid NOT NULL, details jsonb NOT NULL
);

-- The console may complete an invitation, not replace a factor or release a hold.
-- The normal activate() transaction already checked the invitation and set the hash.
CREATE FUNCTION ode_setup.confirm_initial(target uuid, sealed bytea, counter bigint)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    UPDATE public.workforce_account SET factor=sealed,last_step=counter
        WHERE principal_id=target AND NOT suspended AND invitation IS NULL
        AND password_hash IS NOT NULL AND factor IS NULL AND public.workforce_enabled(target);
    IF NOT FOUND THEN
        RAISE EXCEPTION 'initial activation required' USING ERRCODE='42501';
    END IF;
    INSERT INTO public.workforce_security_event(principal_id,action)
        VALUES(target,'activation'),(target,'confirmation');
END $$;
REVOKE ALL ON FUNCTION ode_setup.confirm_initial(uuid,bytea,bigint) FROM PUBLIC;

-- No direct stock write privilege, including for the provisioning login. Lock the offer
-- even before the first ceiling exists. A separate read after the wait sees a just-
-- committed acceptance (0020); concurrent cancellation can only reduce commitments.
CREATE FUNCTION ode_setup.verify_stock(actor uuid, selected uuid, target uuid, ceiling integer)
RETURNS TABLE(previous integer, committed bigint, units integer)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM public.workforce_account a JOIN public.principal p ON p.id=a.principal_id
                   WHERE p.enabled AND a.principal_id=actor AND a.is_owner AND NOT a.suspended
                   AND a.factor IS NOT NULL) THEN
        RAISE EXCEPTION 'owner required' USING ERRCODE='42501';
    END IF;
    PERFORM o.id FROM public.offer o
        JOIN public.partner_site ps ON ps.seller_id=o.seller_id AND ps.site_id=selected
        JOIN public.seller s ON s.id=o.seller_id AND NOT s.own_stock
        WHERE o.id=target AND NOT EXISTS (SELECT FROM public.partner_site other
            WHERE other.seller_id=o.seller_id AND other.site_id<>selected)
        FOR NO KEY UPDATE OF o;
    IF NOT FOUND THEN RETURN; END IF;
    SELECT v.units,v.units-f.units INTO previous,committed
        FROM public.partner_verified_stock v JOIN public.partner_free_stock f USING(offer_id)
        WHERE v.offer_id=target FOR UPDATE OF v;
    committed := coalesce(committed,0);
    IF ceiling < committed THEN
        units := NULL;
        RETURN NEXT;
        RETURN;
    END IF;
    INSERT INTO public.partner_verified_stock(offer_id,units) VALUES(target,ceiling)
        ON CONFLICT(offer_id) DO UPDATE SET units=excluded.units;
    INSERT INTO ode_setup.event(actor_id,site_id,action,reason,target_id,details)
        VALUES(actor,selected,'stock','verified_count',target,
               jsonb_build_object('previous',previous,'committed',committed,'units',ceiling));
    units := ceiling;
    RETURN NEXT;
END $$;
REVOKE ALL ON FUNCTION ode_setup.verify_stock(uuid,uuid,uuid,integer) FROM PUBLIC;
