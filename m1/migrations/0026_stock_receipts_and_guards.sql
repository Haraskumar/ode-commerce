-- Forward migration 0026 (N1B-01, N1B-02, Section C hardening):
-- 1. Durable atomic receipts for owner stock-add (required ref) and stock-free (optional ref),
--    scoped uniquely to (site_id, lower(ref)) and bound to seller, offer, operation and payload.
-- 2. Optimistic snapshot guard on stock-free (expected_ceiling + expected_committed) under offer lock.
-- 3. Drop unguarded 4-arg adjust_stock / set_free_stock overloads.
-- 4. Revoke unused default PUBLIC EXECUTE on protect_sku_code() and unused UPDATE(code) on sku.

CREATE TABLE ode_setup.stock_receipt (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    happened_at timestamptz NOT NULL DEFAULT clock_timestamp(),
    site_id uuid NOT NULL REFERENCES public.site,
    seller_id uuid NOT NULL REFERENCES public.seller,
    offer_id uuid NOT NULL REFERENCES public.offer,
    actor_id uuid NOT NULL REFERENCES public.workforce_account,
    ref text NOT NULL CHECK (ref ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{1,63}$'),
    operation text NOT NULL CHECK (operation IN ('stock_add', 'stock_free')),
    delta integer,
    free_units integer,
    expected_ceiling integer,
    expected_committed bigint,
    receipt jsonb NOT NULL,
    CONSTRAINT stock_receipt_payload_check CHECK (
        (operation = 'stock_add' AND delta IS NOT NULL AND delta <> 0
            AND free_units IS NULL AND expected_ceiling IS NULL AND expected_committed IS NULL)
        OR
        (operation = 'stock_free' AND delta IS NULL AND free_units IS NOT NULL AND free_units >= 0
            AND expected_committed IS NOT NULL AND expected_committed >= 0
            AND (expected_ceiling IS NULL OR expected_ceiling >= 0))
    )
);
CREATE UNIQUE INDEX stock_receipt_site_ref_key ON ode_setup.stock_receipt(site_id, lower(ref));
REVOKE ALL ON TABLE ode_setup.stock_receipt FROM PUBLIC;

DROP FUNCTION ode_setup.adjust_stock(uuid, uuid, uuid, integer);
DROP FUNCTION ode_setup.set_free_stock(uuid, uuid, uuid, integer);

-- Idempotent physical stock adjustment: requires a stable caller-supplied receipt reference.
-- Lock order: owner check -> receipt advisory lock -> offer lock -> partner_verified_stock lock.
CREATE FUNCTION ode_setup.adjust_stock(
    actor uuid,
    selected uuid,
    target uuid,
    delta integer,
    p_ref text
)
RETURNS TABLE(
    status text,
    replayed boolean,
    ref text,
    previous integer,
    committed bigint,
    units integer,
    free bigint,
    receipt jsonb
)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    v_ref text;
    v_seller uuid;
    v_existing ode_setup.stock_receipt%ROWTYPE;
    v_prev integer;
    v_comm bigint;
    v_next bigint;
    v_units integer;
    v_free bigint;
    v_receipt jsonb;
BEGIN
    IF NOT EXISTS (
        SELECT FROM public.workforce_account a JOIN public.principal p ON p.id=a.principal_id
        WHERE p.enabled AND a.principal_id=actor AND a.is_owner AND NOT a.suspended
          AND a.factor IS NOT NULL
    ) THEN
        RAISE EXCEPTION 'owner required' USING ERRCODE='42501';
    END IF;
    v_ref := btrim(p_ref);
    IF delta IS NULL OR delta = 0 OR v_ref IS NULL OR v_ref !~ '^[A-Za-z0-9][A-Za-z0-9._:-]{1,63}$' THEN
        RAISE EXCEPTION 'invalid adjustment input' USING ERRCODE='22023';
    END IF;
    PERFORM pg_advisory_xact_lock(hashtextextended('ode-stock-ref:' || selected::text || ':' || lower(v_ref), 0));
    IF NOT ode_setup.lock_site_offer(actor, selected, target) THEN
        RETURN;
    END IF;
    SELECT o.seller_id INTO v_seller FROM public.offer o WHERE o.id=target;

    SELECT * INTO v_existing FROM ode_setup.stock_receipt r
        WHERE r.site_id=selected AND lower(r.ref)=lower(v_ref);
    IF FOUND THEN
        IF v_existing.operation='stock_add'
           AND v_existing.offer_id=target
           AND v_existing.seller_id=v_seller
           AND v_existing.delta=delta THEN
            status := 'replayed';
            replayed := true;
            ref := v_existing.ref;
            previous := (v_existing.receipt->>'previous')::integer;
            committed := (v_existing.receipt->>'committed')::bigint;
            units := (v_existing.receipt->>'units')::integer;
            free := (v_existing.receipt->>'free')::bigint;
            receipt := v_existing.receipt;
            RETURN NEXT;
            RETURN;
        END IF;
        status := 'conflict';
        replayed := false;
        ref := v_ref;
        RETURN NEXT;
        RETURN;
    END IF;

    SELECT v.units, v.units - f.units INTO v_prev, v_comm
        FROM public.partner_verified_stock v JOIN public.partner_free_stock f USING(offer_id)
        WHERE v.offer_id=target FOR UPDATE OF v;
    IF NOT FOUND THEN
        status := 'uninitialized';
        replayed := false;
        ref := v_ref;
        previous := NULL;
        committed := 0;
        RETURN NEXT;
        RETURN;
    END IF;

    v_next := v_prev::bigint + delta::bigint;
    IF v_next < v_comm THEN
        status := 'below_committed';
        replayed := false;
        ref := v_ref;
        previous := v_prev;
        committed := v_comm;
        RETURN NEXT;
        RETURN;
    END IF;
    IF v_next > 2147483647 THEN
        status := 'overflow';
        replayed := false;
        ref := v_ref;
        previous := v_prev;
        committed := v_comm;
        RETURN NEXT;
        RETURN;
    END IF;

    v_units := v_next::integer;
    v_free := v_next - v_comm;
    v_receipt := jsonb_build_object(
        'ref', v_ref, 'operation', 'stock_add', 'site_id', selected, 'seller_id', v_seller,
        'offer_id', target, 'delta', delta, 'previous', v_prev, 'committed', v_comm,
        'units', v_units, 'free', v_free
    );

    UPDATE public.partner_verified_stock SET units=v_units WHERE offer_id=target;
    INSERT INTO ode_setup.stock_receipt(site_id, seller_id, offer_id, actor_id, ref, operation, delta, receipt)
        VALUES(selected, v_seller, target, actor, v_ref, 'stock_add', delta, v_receipt);
    INSERT INTO ode_setup.event(actor_id, site_id, action, reason, target_id, details)
        VALUES(actor, selected, 'stock', 'physical_adjustment', target, v_receipt);

    status := 'applied';
    replayed := false;
    ref := v_ref;
    previous := v_prev;
    committed := v_comm;
    units := v_units;
    free := v_free;
    receipt := v_receipt;
    RETURN NEXT;
END $$;
REVOKE ALL ON FUNCTION ode_setup.adjust_stock(uuid, uuid, uuid, integer, text) FROM PUBLIC;

-- Optimistically guarded unallocated-pack recount: rejects stale observed ceiling/committed counts.
-- Optional p_ref provides an atomic replayable receipt identical to adjust_stock.
CREATE FUNCTION ode_setup.set_free_stock(
    actor uuid,
    selected uuid,
    target uuid,
    p_free_units integer,
    p_expected_ceiling integer,
    p_expected_committed bigint,
    p_ref text DEFAULT NULL
)
RETURNS TABLE(
    status text,
    replayed boolean,
    ref text,
    previous integer,
    committed bigint,
    units integer,
    free bigint,
    receipt jsonb
)
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE
    v_ref text;
    v_seller uuid;
    v_existing ode_setup.stock_receipt%ROWTYPE;
    v_prev integer;
    v_comm bigint;
    v_next bigint;
    v_units integer;
    v_receipt jsonb;
BEGIN
    IF NOT EXISTS (
        SELECT FROM public.workforce_account a JOIN public.principal p ON p.id=a.principal_id
        WHERE p.enabled AND a.principal_id=actor AND a.is_owner AND NOT a.suspended
          AND a.factor IS NOT NULL
    ) THEN
        RAISE EXCEPTION 'owner required' USING ERRCODE='42501';
    END IF;
    IF p_free_units IS NULL OR p_free_units < 0
       OR (p_expected_ceiling IS NOT NULL AND p_expected_ceiling < 0)
       OR p_expected_committed IS NULL OR p_expected_committed < 0 THEN
        RAISE EXCEPTION 'invalid recount input' USING ERRCODE='22023';
    END IF;
    IF p_ref IS NOT NULL THEN
        v_ref := btrim(p_ref);
        IF v_ref !~ '^[A-Za-z0-9][A-Za-z0-9._:-]{1,63}$' THEN
            RAISE EXCEPTION 'invalid receipt ref' USING ERRCODE='22023';
        END IF;
        PERFORM pg_advisory_xact_lock(hashtextextended('ode-stock-ref:' || selected::text || ':' || lower(v_ref), 0));
    END IF;
    IF NOT ode_setup.lock_site_offer(actor, selected, target) THEN
        RETURN;
    END IF;
    SELECT o.seller_id INTO v_seller FROM public.offer o WHERE o.id=target;

    IF v_ref IS NOT NULL THEN
        SELECT * INTO v_existing FROM ode_setup.stock_receipt r
            WHERE r.site_id=selected AND lower(r.ref)=lower(v_ref);
        IF FOUND THEN
            IF v_existing.operation='stock_free'
               AND v_existing.offer_id=target
               AND v_existing.seller_id=v_seller
               AND v_existing.free_units=p_free_units
               AND v_existing.expected_ceiling IS NOT DISTINCT FROM p_expected_ceiling
               AND v_existing.expected_committed=p_expected_committed THEN
                status := 'replayed';
                replayed := true;
                ref := v_existing.ref;
                previous := (v_existing.receipt->>'previous')::integer;
                committed := (v_existing.receipt->>'committed')::bigint;
                units := (v_existing.receipt->>'units')::integer;
                free := (v_existing.receipt->>'free')::bigint;
                receipt := v_existing.receipt;
                RETURN NEXT;
                RETURN;
            END IF;
            status := 'conflict';
            replayed := false;
            ref := v_ref;
            RETURN NEXT;
            RETURN;
        END IF;
    END IF;

    SELECT v.units, v.units - f.units INTO v_prev, v_comm
        FROM public.partner_verified_stock v JOIN public.partner_free_stock f USING(offer_id)
        WHERE v.offer_id=target FOR UPDATE OF v;
    v_comm := coalesce(v_comm, 0);

    IF v_prev IS DISTINCT FROM p_expected_ceiling OR v_comm IS DISTINCT FROM p_expected_committed THEN
        status := 'stale';
        replayed := false;
        ref := v_ref;
        previous := v_prev;
        committed := v_comm;
        units := v_prev;
        free := CASE WHEN v_prev IS NULL THEN NULL ELSE v_prev::bigint - v_comm END;
        RETURN NEXT;
        RETURN;
    END IF;

    v_next := v_comm + p_free_units::bigint;
    IF v_next > 2147483647 THEN
        status := 'overflow';
        replayed := false;
        ref := v_ref;
        previous := v_prev;
        committed := v_comm;
        RETURN NEXT;
        RETURN;
    END IF;

    v_units := v_next::integer;
    v_receipt := jsonb_build_object(
        'operation', 'stock_free', 'site_id', selected, 'seller_id', v_seller,
        'offer_id', target, 'expected_ceiling', p_expected_ceiling,
        'expected_committed', p_expected_committed, 'previous', v_prev,
        'committed', v_comm, 'units', v_units, 'free', p_free_units::bigint
    ) || CASE WHEN v_ref IS NOT NULL THEN jsonb_build_object('ref', v_ref) ELSE '{}'::jsonb END;

    INSERT INTO public.partner_verified_stock(offer_id, units) VALUES(target, v_units)
        ON CONFLICT(offer_id) DO UPDATE SET units=excluded.units;
    IF v_ref IS NOT NULL THEN
        INSERT INTO ode_setup.stock_receipt(
            site_id, seller_id, offer_id, actor_id, ref, operation,
            free_units, expected_ceiling, expected_committed, receipt
        ) VALUES(
            selected, v_seller, target, actor, v_ref, 'stock_free',
            p_free_units, p_expected_ceiling, p_expected_committed, v_receipt
        );
    END IF;
    INSERT INTO ode_setup.event(actor_id, site_id, action, reason, target_id, details)
        VALUES(actor, selected, 'stock', 'reconcile_free', target, v_receipt);

    status := 'applied';
    replayed := false;
    ref := v_ref;
    previous := v_prev;
    committed := v_comm;
    units := v_units;
    free := p_free_units::bigint;
    receipt := v_receipt;
    RETURN NEXT;
END $$;
REVOKE ALL ON FUNCTION ode_setup.set_free_stock(uuid, uuid, uuid, integer, integer, bigint, text) FROM PUBLIC;

-- Hardening (Section C): revoke default PUBLIC execute on trigger helper and unused SKU code UPDATE grant.
REVOKE ALL ON FUNCTION ode_setup.protect_sku_code() FROM PUBLIC;
DO $$BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname='ode_provision') THEN
        EXECUTE 'REVOKE UPDATE(code) ON public.sku FROM ode_provision';
    END IF;
END$$;
