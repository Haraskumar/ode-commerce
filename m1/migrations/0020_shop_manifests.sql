-- The sealed original goods charges already contain immutable per-offer quantities.
-- The request's original offer FK remains a representative line, not the stock balance.
CREATE VIEW direct_goods AS
SELECT l.order_id,l.offer_id,l.seller_id,l.product_label,l.pack_label,c.qty,c.unit_paise
FROM partner_request r JOIN order_line l ON l.order_id=r.order_id AND l.seller_id=r.seller_id
JOIN charge c ON c.line_id=l.id AND c.kind='goods' JOIN revision v ON v.id=c.revision_id AND v.seq=1;
CREATE OR REPLACE VIEW partner_free_stock AS
SELECT v.offer_id,v.units-coalesce(sum(g.qty) FILTER(WHERE p.id IS NOT NULL),0) AS units
FROM partner_verified_stock v LEFT JOIN direct_goods g ON g.offer_id=v.offer_id
LEFT JOIN partner_decision d ON d.order_id=g.order_id AND d.outcome='accepted'
LEFT JOIN purchase p ON p.id=d.order_id AND p.state<>'cancelled'
GROUP BY v.offer_id,v.units;

CREATE FUNCTION direct_manifest(target uuid) RETURNS jsonb LANGUAGE sql STABLE AS $$
    SELECT jsonb_agg(jsonb_build_object('offerId',offer_id,'quantity',qty) ORDER BY offer_id)
        FROM public.direct_goods WHERE order_id=target
$$;
CREATE OR REPLACE FUNCTION m4_decision_offer(target uuid,actor uuid)
RETURNS TABLE(listed boolean) LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM public.partner_request r JOIN public.m4_vendor_scope(actor) s
        ON s.seller_id=r.seller_id WHERE r.order_id=target) THEN RETURN; END IF;
    PERFORM o.id FROM public.offer o JOIN public.direct_goods g ON g.offer_id=o.id
        WHERE g.order_id=target ORDER BY o.id FOR NO KEY UPDATE OF o;
    PERFORM v.offer_id FROM public.partner_verified_stock v JOIN public.direct_goods g USING(offer_id)
        WHERE g.order_id=target ORDER BY v.offer_id FOR SHARE OF v;
    RETURN QUERY SELECT bool_and(o.listed) FROM public.direct_goods g JOIN public.offer o ON o.id=g.offer_id
        WHERE g.order_id=target HAVING count(*)>0;
END $$;

CREATE FUNCTION direct_supply_ok(target uuid,packing boolean) RETURNS boolean LANGUAGE sql VOLATILE AS $$
    SELECT EXISTS (SELECT FROM public.direct_goods WHERE order_id=target)
       AND NOT EXISTS (SELECT FROM public.direct_goods g
         LEFT JOIN public.partner_free_stock v ON v.offer_id=g.offer_id
         LEFT JOIN public.partner_availability a ON a.offer_id=g.offer_id
         WHERE g.order_id=target AND (v.units IS NULL OR v.units < CASE WHEN packing THEN 0 ELSE g.qty END
              OR (NOT packing AND coalesce(a.units,0)<g.qty)))
$$;
CREATE FUNCTION guard_complete_claim() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    -- The preceding partner_claim_guard holds the purchase, sorted offers and verified rows.
    IF NOT direct_supply_ok(NEW.order_id,false) THEN
        RAISE EXCEPTION 'incomplete shop claim' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER zz_all_goods_claim BEFORE INSERT ON partner_decision FOR EACH ROW
    WHEN (NEW.outcome='accepted') EXECUTE FUNCTION guard_complete_claim();

ALTER TABLE shop_ready DROP CONSTRAINT shop_ready_quantity_check, ADD CHECK(quantity>0),
    ADD COLUMN manifest jsonb;
ALTER TABLE shop_release ADD COLUMN manifest jsonb;
ALTER TABLE delivery_task ADD COLUMN pickup_manifest jsonb;
CREATE FUNCTION check_attested_manifest() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE expected jsonb; supplied jsonb;
BEGIN
    expected := direct_manifest(NEW.order_id);
    IF TG_TABLE_NAME='shop_ready' THEN
        IF NOT direct_supply_ok(NEW.order_id,true) THEN RAISE EXCEPTION 'lost claim' USING ERRCODE='23514'; END IF;
        supplied := coalesce(NEW.manifest,jsonb_build_array(jsonb_build_object('offerId',NEW.offer_id,'quantity',NEW.quantity)));
    ELSE
        supplied := coalesce(NEW.manifest,jsonb_build_array(jsonb_build_object('offerId',NEW.offer_id,'quantity',1)));
    END IF;
    IF expected IS NULL OR supplied IS DISTINCT FROM expected THEN
        RAISE EXCEPTION 'manifest mismatch' USING ERRCODE='23514'; END IF;
    NEW.manifest := supplied;
    RETURN NEW;
END $$;
CREATE TRIGGER zz_pack_manifest BEFORE INSERT ON shop_ready FOR EACH ROW EXECUTE FUNCTION check_attested_manifest();
CREATE TRIGGER zz_release_manifest BEFORE INSERT ON shop_release FOR EACH ROW EXECUTE FUNCTION check_attested_manifest();

CREATE FUNCTION check_pickup_manifest() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE expected jsonb; supplied jsonb;
BEGIN
    expected := direct_manifest(NEW.order_id);
    SELECT coalesce(NEW.pickup_manifest,jsonb_build_array(jsonb_build_object('offerId',h.offer_id,'quantity',1)))
        INTO supplied FROM shop_release h JOIN m4_current_assignment a USING(order_id)
        WHERE h.assignment_version=a.version AND h.order_id=NEW.order_id;
    IF expected IS NULL OR supplied IS DISTINCT FROM expected THEN
        RAISE EXCEPTION 'pickup manifest mismatch' USING ERRCODE='23514'; END IF;
    NEW.pickup_manifest := supplied;
    RETURN NEW;
END $$;
CREATE TRIGGER zz_pickup_manifest BEFORE UPDATE OF holder_id ON delivery_task FOR EACH ROW
    WHEN (OLD.shop_order_id IS NOT NULL AND OLD.holder_id IS NULL AND NEW.holder_id IS NOT NULL)
    EXECUTE FUNCTION check_pickup_manifest();
CREATE FUNCTION preserve_pickup_manifest() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF OLD.holder_id IS NOT NULL OR OLD.shop_order_id IS NULL OR NEW.holder_id IS NULL THEN
        RAISE EXCEPTION 'pickup manifest outside physical receipt' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER pickup_manifest_write BEFORE UPDATE OF pickup_manifest ON delivery_task
    FOR EACH ROW EXECUTE FUNCTION preserve_pickup_manifest();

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
              AND quoted->>'route'='shop_direct' AND jsonb_array_length(quoted->'lines')>0
              AND NOT EXISTS (SELECT FROM order_line x WHERE x.order_id=NEW.id AND x.seller_id<>pr.seller_id)
              AND NOT EXISTS (SELECT FROM jsonb_array_elements(quoted->'lines') x WHERE
                  (x->>'seller') IS DISTINCT FROM pr.seller_id::text)
              AND jsonb_array_length(quoted->'lines')=(SELECT count(*) FROM order_line x WHERE x.order_id=NEW.id)
              AND NOT EXISTS (SELECT FROM reservation r JOIN order_line x ON x.id=r.line_id WHERE x.order_id=NEW.id))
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
                      CASE WHEN quoted->>'route'='shop_direct' THEN c.qty
                           ELSE (SELECT sum(r.qty) FROM reservation r WHERE r.line_id=l.id) END AS reserved
                      FROM order_line l LEFT JOIN charge c ON c.line_id=l.id
                      WHERE l.order_id=NEW.id) AS actual ON actual.offer_id=q.offer
           WHERE q.offer IS NULL OR actual.offer_id IS NULL OR q.qty IS DISTINCT FROM actual.qty
              OR q.price IS DISTINCT FROM actual.unit_paise OR q.qty IS DISTINCT FROM actual.reserved
       )
    THEN RAISE EXCEPTION 'incomplete checkout' USING ERRCODE='23514'; END IF;
    RETURN NULL;
END $$;
