-- One expiry event can concern multiple lots. Preserve its exact item set even
-- after cancellation changes the current disposition of the remaining picks.
CREATE TABLE packing_expiry_item (
    order_id uuid NOT NULL, version integer NOT NULL,
    reservation_id uuid NOT NULL REFERENCES reservation,
    PRIMARY KEY(order_id,version,reservation_id),
    FOREIGN KEY(order_id,version) REFERENCES packing_event(order_id,version) DEFERRABLE INITIALLY DEFERRED
);

CREATE OR REPLACE FUNCTION m2_settle_holds(target uuid, issue boolean, actor uuid, event_time timestamptz)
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
        -- Use the same locked inventory snapshot for validation and attribution.
        -- The packing command appends the matching event before this transaction commits.
        WITH flagged AS (
            UPDATE public.reservation r SET disposition='awaiting_inspection'
            FROM public.order_line l, public.lot b, public.offer o, public.sku k
            WHERE l.id=r.line_id AND l.order_id=target AND b.id=r.lot_id
              AND o.id=r.offer_id AND k.id=o.sku_id
              AND (b.expiry<(event_time AT TIME ZONE 'Asia/Kolkata')::date OR
                   (b.expiry IS NULL AND k.requires_expiry))
            RETURNING r.id
        )
        INSERT INTO public.packing_expiry_item(order_id,version,reservation_id)
        SELECT p.id,p.fulfilment_version+1,f.id FROM public.purchase p CROSS JOIN flagged f WHERE p.id=target;
        IF FOUND THEN
            UPDATE public.packing SET phase='hold',hold_reason='expired' WHERE order_id=target;
            RETURN;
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
