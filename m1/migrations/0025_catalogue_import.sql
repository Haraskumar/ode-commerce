-- Additive N1B schema: immutable business SKU codes, metadata-safe import audit,
-- create-only initial stock and owner-friendly physical stock reconciliation.
-- Existing migrations, inventory invariants and historical orders stay untouched.

ALTER TABLE public.sku ADD COLUMN code text
    CHECK (code ~ '^[A-Za-z0-9][A-Za-z0-9._-]{1,63}$');
CREATE UNIQUE INDEX sku_code_key ON public.sku(lower(code)) WHERE code IS NOT NULL;

CREATE FUNCTION ode_setup.protect_sku_code() RETURNS trigger
LANGUAGE plpgsql SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    IF OLD.code IS NOT NULL AND NEW.code IS DISTINCT FROM OLD.code THEN
        RAISE EXCEPTION 'sku code is immutable' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER sku_code_immutable BEFORE UPDATE OF code ON public.sku
    FOR EACH ROW EXECUTE FUNCTION ode_setup.protect_sku_code();

ALTER TABLE ode_setup.event DROP CONSTRAINT event_action_check;
ALTER TABLE ode_setup.event ADD CONSTRAINT event_action_check
    CHECK (action IN ('area','slot','shop','sku','offer','stock','import'));

-- Verify actor is an active MFA-enrolled owner and offer belongs strictly to selected single-site shop.
CREATE FUNCTION ode_setup.lock_site_offer(actor uuid, selected uuid, target uuid)
RETURNS boolean LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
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
    RETURN FOUND;
END $$;
REVOKE ALL ON FUNCTION ode_setup.lock_site_offer(uuid,uuid,uuid) FROM PUBLIC;

-- Create-only initial verified stock for CSV imports. Never overwrites or replenishes an existing row.
CREATE FUNCTION ode_setup.init_stock(actor uuid, selected uuid, target uuid, ceiling integer)
RETURNS TABLE(created boolean, units integer)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    IF ceiling IS NULL OR ceiling < 0 THEN
        RAISE EXCEPTION 'invalid ceiling' USING ERRCODE='22023';
    END IF;
    IF NOT ode_setup.lock_site_offer(actor, selected, target) THEN
        RETURN;
    END IF;
    INSERT INTO public.partner_verified_stock(offer_id,units) VALUES(target,ceiling)
        ON CONFLICT(offer_id) DO NOTHING;
    IF FOUND THEN
        INSERT INTO ode_setup.event(actor_id,site_id,action,reason,target_id,details)
            VALUES(actor,selected,'stock','import_initial',target,
                   jsonb_build_object('previous',NULL,'committed',0,'units',ceiling));
        created := true;
        units := ceiling;
    ELSE
        SELECT v.units INTO units FROM public.partner_verified_stock v WHERE v.offer_id=target;
        created := false;
    END IF;
    RETURN NEXT;
END $$;
REVOKE ALL ON FUNCTION ode_setup.init_stock(uuid,uuid,uuid,integer) FROM PUBLIC;

-- Add newly received physical stock to an existing verified ceiling without manual sales math.
CREATE FUNCTION ode_setup.adjust_stock(actor uuid, selected uuid, target uuid, delta integer)
RETURNS TABLE(previous integer, committed bigint, units integer, free bigint)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    next_ceiling bigint;
BEGIN
    IF delta IS NULL OR delta = 0 THEN
        RAISE EXCEPTION 'non-zero delta required' USING ERRCODE='22023';
    END IF;
    IF NOT ode_setup.lock_site_offer(actor, selected, target) THEN
        RETURN;
    END IF;
    SELECT v.units, v.units - f.units INTO previous, committed
        FROM public.partner_verified_stock v JOIN public.partner_free_stock f USING(offer_id)
        WHERE v.offer_id=target FOR UPDATE OF v;
    IF NOT FOUND THEN
        previous := NULL;
        committed := 0;
        units := NULL;
        free := NULL;
        RETURN NEXT;
        RETURN;
    END IF;
    next_ceiling := previous::bigint + delta::bigint;
    IF next_ceiling < committed OR next_ceiling > 2147483647 THEN
        units := NULL;
        free := NULL;
        RETURN NEXT;
        RETURN;
    END IF;
    units := next_ceiling::integer;
    free := next_ceiling - committed;
    UPDATE public.partner_verified_stock SET units=next_ceiling::integer WHERE offer_id=target;
    INSERT INTO ode_setup.event(actor_id,site_id,action,reason,target_id,details)
        VALUES(actor,selected,'stock','physical_adjustment',target,
               jsonb_build_object('previous',previous,'delta',delta,'committed',committed,'units',units,'free',free));
    RETURN NEXT;
END $$;
REVOKE ALL ON FUNCTION ode_setup.adjust_stock(uuid,uuid,uuid,integer) FROM PUBLIC;

-- Reconcile physically counted unsold/available packs directly: ceiling = committed + free_units.
CREATE FUNCTION ode_setup.set_free_stock(actor uuid, selected uuid, target uuid, free_units integer)
RETURNS TABLE(previous integer, committed bigint, units integer, free bigint)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    next_ceiling bigint;
BEGIN
    IF free_units IS NULL OR free_units < 0 THEN
        RAISE EXCEPTION 'non-negative count required' USING ERRCODE='22023';
    END IF;
    IF NOT ode_setup.lock_site_offer(actor, selected, target) THEN
        RETURN;
    END IF;
    SELECT v.units, v.units - f.units INTO previous, committed
        FROM public.partner_verified_stock v JOIN public.partner_free_stock f USING(offer_id)
        WHERE v.offer_id=target FOR UPDATE OF v;
    committed := coalesce(committed, 0);
    next_ceiling := committed + free_units::bigint;
    IF next_ceiling > 2147483647 THEN
        units := NULL;
        free := NULL;
        RETURN NEXT;
        RETURN;
    END IF;
    units := next_ceiling::integer;
    free := free_units::bigint;
    INSERT INTO public.partner_verified_stock(offer_id,units) VALUES(target,units)
        ON CONFLICT(offer_id) DO UPDATE SET units=excluded.units;
    INSERT INTO ode_setup.event(actor_id,site_id,action,reason,target_id,details)
        VALUES(actor,selected,'stock','reconcile_free',target,
               jsonb_build_object('previous',previous,'committed',committed,'units',units,'free',free));
    RETURN NEXT;
END $$;
REVOKE ALL ON FUNCTION ode_setup.set_free_stock(uuid,uuid,uuid,integer) FROM PUBLIC;

-- Non-PII per-offer breakdown of committed units (open accepted vs delivered) for owner console show.
CREATE FUNCTION ode_setup.stock_summary(selected uuid)
RETURNS TABLE(offer_id uuid, accepted_open bigint, delivered bigint, committed bigint)
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
    SELECT o.id AS offer_id,
           coalesce(sum(g.qty) FILTER (WHERE p.id IS NOT NULL AND p.state<>'delivered'),0) AS accepted_open,
           coalesce(sum(g.qty) FILTER (WHERE p.id IS NOT NULL AND p.state='delivered'),0) AS delivered,
           coalesce(sum(g.qty) FILTER (WHERE p.id IS NOT NULL),0) AS committed
    FROM public.partner_site ps
    JOIN public.offer o ON o.seller_id=ps.seller_id
    LEFT JOIN public.direct_goods g ON g.offer_id=o.id
    LEFT JOIN public.partner_decision d ON d.order_id=g.order_id AND d.outcome='accepted'
    LEFT JOIN public.purchase p ON p.id=d.order_id AND p.state<>'cancelled'
    WHERE ps.site_id=selected
    GROUP BY o.id
$$;
REVOKE ALL ON FUNCTION ode_setup.stock_summary(uuid) FROM PUBLIC;
