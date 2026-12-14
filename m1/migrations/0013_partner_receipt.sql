-- Physical stock is fixture-verified separately from the shop's indicative report.
CREATE TABLE partner_verified_stock (
    offer_id uuid PRIMARY KEY REFERENCES offer, units integer NOT NULL CHECK (units>=0)
);
CREATE TABLE partner_request (
    order_id uuid PRIMARY KEY REFERENCES purchase, offer_id uuid NOT NULL, seller_id uuid NOT NULL,
    site_id uuid NOT NULL, respond_by timestamptz NOT NULL,
    FOREIGN KEY(order_id,offer_id) REFERENCES order_line(order_id,offer_id),
    FOREIGN KEY(offer_id,seller_id) REFERENCES offer(id,seller_id),
    FOREIGN KEY(site_id,seller_id) REFERENCES partner_site(site_id,seller_id)
);
CREATE INDEX partner_request_shop ON partner_request(seller_id,order_id);
CREATE TRIGGER zz_partner_before_seal AFTER INSERT ON partner_request
    FOR EACH ROW EXECUTE FUNCTION guard_m1_insert();

CREATE TABLE partner_decision (
    order_id uuid PRIMARY KEY REFERENCES partner_request, actor_id uuid NOT NULL REFERENCES principal,
    command_key text NOT NULL, digest text NOT NULL, happened_at timestamptz NOT NULL,
    outcome text NOT NULL CHECK(outcome IN ('accepted','declined','stock_shortage','late','window_unavailable')),
    ready_at timestamptz, delivery_eta timestamptz, version integer NOT NULL,
    UNIQUE(actor_id,command_key),
    CHECK ((outcome='accepted' AND ready_at IS NOT NULL AND delivery_eta>=ready_at AND delivery_eta IS NOT NULL)
        OR (outcome<>'accepted' AND ready_at IS NULL AND delivery_eta IS NULL))
);
-- An accepted decision is the one-unit claim. Cancellation releases it without erasing history.
CREATE VIEW partner_free_stock AS
SELECT v.offer_id, v.units-count(p.id) AS units FROM partner_verified_stock v
LEFT JOIN partner_request r ON r.offer_id=v.offer_id
LEFT JOIN partner_decision d ON d.order_id=r.order_id AND d.outcome='accepted'
LEFT JOIN purchase p ON p.id=d.order_id AND p.state<>'cancelled'
GROUP BY v.offer_id,v.units;
CREATE INDEX partner_request_stock ON partner_request(offer_id);
CREATE FUNCTION m4_decision_offer(target uuid, actor uuid)
RETURNS TABLE(listed boolean) LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    RETURN QUERY SELECT o.listed FROM public.partner_request r JOIN public.offer o ON o.id=r.offer_id
        JOIN public.m4_vendor_scope(actor) g ON g.seller_id=r.seller_id
        WHERE r.order_id=target FOR NO KEY UPDATE OF o;
    IF FOUND THEN
        -- A fixture inventory correction must not interleave the check and the claim.
        PERFORM v.offer_id FROM public.partner_verified_stock v JOIN public.partner_request r USING(offer_id)
        WHERE r.order_id=target FOR SHARE OF v;
    END IF;
END $$;
REVOKE ALL ON FUNCTION m4_decision_offer(uuid,uuid) FROM PUBLIC;

-- Also enforce the last-unit and live-owner guards for a direct runtime insert.
CREATE FUNCTION m4_guard_decision() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,pg_temp AS $$
DECLARE target public.partner_request; listed boolean; live_version integer;
BEGIN
    SELECT * INTO STRICT target FROM public.partner_request WHERE order_id=NEW.order_id;
    SELECT fulfilment_version INTO live_version FROM public.purchase
        WHERE id=target.order_id AND state='received' FOR UPDATE;
    SELECT x.listed INTO listed FROM public.m4_decision_offer(NEW.order_id,NEW.actor_id) x;
    IF listed IS NULL OR live_version IS NULL OR NEW.version<>live_version+1 THEN
        RAISE EXCEPTION 'invalid partner transition' USING ERRCODE='23514';
    END IF;
    IF NEW.outcome='accepted' THEN
        PERFORM 1 FROM public.partner_verified_stock WHERE offer_id=target.offer_id FOR SHARE;
        IF NOT FOUND OR NOT listed OR NEW.happened_at>=target.respond_by
            OR NOT EXISTS (SELECT FROM public.partner_free_stock WHERE offer_id=target.offer_id AND units>0)
            OR NOT EXISTS (SELECT FROM public.partner_availability WHERE offer_id=target.offer_id AND units>0)
            OR NOT EXISTS (SELECT FROM public.m4_service_terms(target.site_id,target.seller_id))
        THEN RAISE EXCEPTION 'partner claim unavailable' USING ERRCODE='23514'; END IF;
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER partner_claim_guard BEFORE INSERT ON partner_decision
    FOR EACH ROW EXECUTE FUNCTION m4_guard_decision();
CREATE VIEW partner_availability AS
SELECT o.id AS offer_id, CASE WHEN e.quantity IS NULL THEN 0
    ELSE least(e.quantity,coalesce(v.units,e.quantity)) END AS units
FROM offer o JOIN seller s ON s.id=o.seller_id AND NOT s.own_stock
LEFT JOIN LATERAL (SELECT quantity FROM vendor_availability_event
    WHERE offer_id=o.id ORDER BY version DESC LIMIT 1) e ON true
LEFT JOIN partner_free_stock v ON v.offer_id=o.id;

-- Retain the own-stock path; the only additional bound-cart source is an explicitly served shop.
CREATE OR REPLACE FUNCTION check_bound_cart_scope() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    bound_site uuid;
BEGIN
    SELECT site_id INTO STRICT bound_site FROM cart WHERE id=NEW.cart_id FOR SHARE;
    IF bound_site IS NULL THEN RETURN NULL; END IF;
    IF TG_TABLE_NAME='quote' THEN
        IF NEW.site_id<>bound_site THEN
            RAISE EXCEPTION 'quote outside cart site' USING ERRCODE='23514', CONSTRAINT='quote_cart_site_scope';
        END IF;
    ELSIF NOT EXISTS (SELECT 1 FROM site s JOIN offer o ON o.seller_id=s.seller_id
                      WHERE s.id=bound_site AND o.id=NEW.offer_id)
          AND NOT EXISTS (SELECT 1 FROM offer o CROSS JOIN LATERAL m4_service_terms(bound_site,o.seller_id) a
                          WHERE o.id=NEW.offer_id AND NEW.qty=1) THEN
        RAISE EXCEPTION 'offer outside cart seller' USING ERRCODE='23514', CONSTRAINT='cart_item_seller_scope';
    END IF;
    RETURN NULL;
END $$;

-- Keep all M1 money checks. Only one direct partner line with its matching request
-- can stand in place of an own-stock lot reservation.
CREATE OR REPLACE FUNCTION check_initial_bill() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    bill_total bigint;
    quoted jsonb;
BEGIN
    SELECT total_paise INTO STRICT bill_total FROM revision
      WHERE id=NEW.effective_revision_id AND order_id=NEW.id;
    SELECT terms INTO STRICT quoted FROM quote WHERE id=NEW.quote_id;
    -- The route tag and one-unit request must agree in both directions. A fabricated
    -- partner lot cannot substitute for an inquiry, or an inquiry for a godown hold.
    IF EXISTS (SELECT 1 FROM order_line l JOIN seller s ON s.id=l.seller_id
               WHERE l.order_id=NEW.id AND NOT s.own_stock)
       OR quoted->>'route'='shop_direct' OR EXISTS (SELECT FROM partner_request WHERE order_id=NEW.id)
    THEN
        IF NOT EXISTS (SELECT FROM partner_request pr JOIN quote qt ON qt.id=NEW.quote_id
            JOIN order_line l ON l.order_id=pr.order_id AND l.offer_id=pr.offer_id
            JOIN seller s ON s.id=l.seller_id AND NOT s.own_stock
            CROSS JOIN LATERAL m4_service_terms(qt.site_id,pr.seller_id) cfg
            WHERE pr.order_id=NEW.id AND pr.site_id=qt.site_id AND pr.seller_id=l.seller_id
              AND quoted->>'route'='shop_direct' AND jsonb_array_length(quoted->'lines')=1
              AND quoted->'lines'->0->>'seller'=l.seller_id::text
              AND (quoted->'lines'->0->>'qty')::integer=1
              AND NOT EXISTS (SELECT FROM reservation r WHERE r.line_id=l.id))
        THEN RAISE EXCEPTION 'invalid direct receipt' USING ERRCODE='23514'; END IF;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM tender WHERE order_id=NEW.id AND expected_paise=bill_total)
       OR NOT EXISTS (SELECT 1 FROM charge WHERE order_id=NEW.id AND kind='fee'
                      AND net_paise=(quoted->>'fee')::bigint)
       OR bill_total IS DISTINCT FROM (SELECT sum(net_paise) FROM charge WHERE order_id=NEW.id)
       OR bill_total <> (quoted->>'total')::bigint
       OR EXISTS (SELECT 1 FROM charge c WHERE c.order_id=NEW.id AND c.net_paise <>
           COALESCE((SELECT sum(amount_paise) FROM allocation WHERE charge_id=c.id),0))
       OR EXISTS (
           SELECT 1 FROM jsonb_to_recordset(quoted->'lines') AS q(offer uuid, qty integer, price bigint)
           FULL JOIN (SELECT l.offer_id, c.qty, c.unit_paise,
                      CASE WHEN quoted->>'route'='shop_direct' THEN 1
                           ELSE (SELECT sum(r.qty) FROM reservation r WHERE r.line_id=l.id) END AS reserved
                      FROM order_line l LEFT JOIN charge c ON c.line_id=l.id
                      WHERE l.order_id=NEW.id) AS actual ON actual.offer_id=q.offer
           WHERE q.offer IS NULL OR actual.offer_id IS NULL OR q.qty IS DISTINCT FROM actual.qty
              OR q.price IS DISTINCT FROM actual.unit_paise OR q.qty IS DISTINCT FROM actual.reserved
       )
    THEN RAISE EXCEPTION 'incomplete checkout' USING ERRCODE='23514'; END IF;
    RETURN NULL;
END $$;
