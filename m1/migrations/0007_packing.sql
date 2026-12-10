-- Keep M1 prices, reservation identities, command results and bill seals intact.
ALTER TABLE purchase ADD COLUMN fulfilment_version integer NOT NULL DEFAULT 1 CHECK (fulfilment_version > 0);
ALTER TABLE purchase DROP CONSTRAINT purchase_state_check,
    ADD CHECK (state IN ('received','confirmed','packed','delivered','cancelled'));
ALTER TABLE tender DROP CONSTRAINT tender_state_check, ADD CHECK (state IN ('due','cancelled'));
ALTER TABLE reservation ADD COLUMN disposition text NOT NULL DEFAULT 'held'
    CHECK (disposition IN ('held','picked','awaiting_inspection','consumed','released')),
    ADD COLUMN bin_ref text;

CREATE TABLE staff_grant (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    principal_id uuid NOT NULL REFERENCES principal,
    role text NOT NULL CHECK (role IN ('manager','packer')),
    zone_id uuid NOT NULL REFERENCES zone,
    site_id uuid, ended_at timestamptz,
    FOREIGN KEY(site_id,zone_id) REFERENCES site(id,zone_id),
    CHECK(role='manager' OR site_id IS NOT NULL)
);
CREATE UNIQUE INDEX active_staff_grant ON staff_grant(principal_id,role,zone_id,site_id)
    NULLS NOT DISTINCT WHERE ended_at IS NULL;
CREATE FUNCTION m2_live_grants(actor uuid, required_role text)
RETURNS TABLE(zone_id uuid,site_id uuid) LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
    SELECT g.zone_id,g.site_id FROM public.staff_grant g JOIN public.principal p ON p.id=g.principal_id
    WHERE g.principal_id=actor AND p.enabled AND g.role=required_role AND g.ended_at IS NULL
    ORDER BY g.id FOR SHARE OF p,g
$$;
REVOKE ALL ON FUNCTION m2_live_grants(uuid,text) FROM PUBLIC;

CREATE TABLE packing (
    order_id uuid PRIMARY KEY REFERENCES purchase,
    packer_id uuid NOT NULL REFERENCES principal,
    phase text NOT NULL CHECK (phase IN ('assigned','picking','hold','complete','cancelled')),
    hold_reason text, checked_at timestamptz, checked_by uuid REFERENCES principal,
    checklist jsonb,
    CHECK ((phase='complete')=(checked_at IS NOT NULL AND checked_by IS NOT NULL AND checklist IS NOT NULL)),
    CHECK (phase <> 'hold' OR hold_reason IS NOT NULL)
);
CREATE INDEX packing_queue ON packing(packer_id, phase);
-- Audit doubles as the durable idempotency result, not a second editable order log.
CREATE TABLE packing_event (
    actor_id uuid NOT NULL REFERENCES principal, operation text NOT NULL,
    command_key text NOT NULL, digest text NOT NULL, order_id uuid NOT NULL REFERENCES purchase,
    happened_at timestamptz NOT NULL, reason text NOT NULL,
    previous_packer uuid REFERENCES principal, assigned_packer uuid REFERENCES principal,
    reservation_id uuid REFERENCES reservation, version integer NOT NULL, order_state text NOT NULL,
    PRIMARY KEY(actor_id,operation,command_key), UNIQUE(order_id,version)
);
CREATE TABLE stock_issue (
    reservation_id uuid PRIMARY KEY REFERENCES reservation,
    issued_qty integer NOT NULL CHECK (issued_qty>0),
    issued_by uuid NOT NULL REFERENCES principal, issued_at timestamptz NOT NULL
);

-- Runtime cannot set lot.cleared. Only the bounded issue/release command may
-- move these counts. The caller holds the purchase lock and live scope guards.
CREATE FUNCTION m2_settle_holds(target uuid, issue boolean, actor uuid, event_time timestamptz)
RETURNS void LANGUAGE plpgsql STRICT SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    PERFORM 1 FROM public.purchase p JOIN public.tender t ON t.order_id=p.id
      WHERE p.id=target AND p.state IN ('received','confirmed') AND t.method='cod' AND t.state='due'
      FOR UPDATE OF p;
    IF NOT FOUND THEN RAISE EXCEPTION 'not an open COD purchase'; END IF;
    IF issue AND NOT EXISTS (
        SELECT 1 FROM public.purchase p JOIN public.quote q ON q.id=p.quote_id
        JOIN public.m2_live_grants(actor,'packer') g ON g.site_id=q.site_id WHERE p.id=target
    ) OR NOT issue AND NOT EXISTS (
        SELECT 1 FROM public.purchase p JOIN public.customer c ON c.id=p.customer_id
        JOIN public.principal a ON a.id=c.principal_id WHERE p.id=target AND a.id=actor AND a.enabled
    ) THEN RAISE EXCEPTION 'not authorized' USING ERRCODE='42501'; END IF;
    PERFORM o.id FROM public.offer o WHERE o.id IN
      (SELECT offer_id FROM public.order_line WHERE order_id=target) ORDER BY o.id FOR NO KEY UPDATE;
    PERFORM b.id FROM public.lot b WHERE b.id IN
      (SELECT r.lot_id FROM public.reservation r JOIN public.order_line l ON l.id=r.line_id
       WHERE l.order_id=target) ORDER BY b.id FOR UPDATE;
    IF issue THEN
        IF NOT EXISTS (SELECT 1 FROM public.packing WHERE order_id=target AND packer_id=actor AND phase='picking')
           OR EXISTS (SELECT 1 FROM public.reservation r JOIN public.order_line l ON l.id=r.line_id
                      WHERE l.order_id=target AND r.disposition<>'picked')
        THEN RAISE EXCEPTION 'packing checks incomplete' USING ERRCODE='23514', CONSTRAINT='packing_not_ready';
        END IF;
        IF EXISTS (SELECT 1 FROM public.reservation r JOIN public.order_line l ON l.id=r.line_id
                   JOIN public.lot b ON b.id=r.lot_id JOIN public.offer o ON o.id=r.offer_id
                   JOIN public.sku k ON k.id=o.sku_id WHERE l.order_id=target AND
                   (b.expiry<(event_time AT TIME ZONE 'Asia/Kolkata')::date OR (b.expiry IS NULL AND k.requires_expiry)))
        THEN RAISE EXCEPTION 'lot needs inspection' USING ERRCODE='23514', CONSTRAINT='packing_expiry_hold';
        END IF;
        INSERT INTO public.stock_issue
          SELECT r.id,r.qty,actor,event_time FROM public.reservation r JOIN public.order_line l ON l.id=r.line_id
          WHERE l.order_id=target;
    END IF;
    UPDATE public.lot b SET held=b.held-m.qty, cleared=b.cleared-(CASE WHEN issue THEN m.qty ELSE 0 END)
    FROM (SELECT r.lot_id,sum(r.qty) AS qty FROM public.reservation r JOIN public.order_line l ON l.id=r.line_id
          WHERE l.order_id=target AND (issue OR r.disposition='held') GROUP BY r.lot_id) m WHERE m.lot_id=b.id;
    UPDATE public.reservation r SET disposition=CASE WHEN issue THEN 'consumed' WHEN r.disposition='held'
        THEN 'released' ELSE 'awaiting_inspection' END
    FROM public.order_line l WHERE l.id=r.line_id AND l.order_id=target;
END $$;
REVOKE ALL ON FUNCTION m2_settle_holds(uuid,boolean,uuid,timestamptz) FROM PUBLIC;
