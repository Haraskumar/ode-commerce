CREATE TABLE shop_ready (
    order_id uuid PRIMARY KEY REFERENCES partner_decision,
    actor_id uuid NOT NULL REFERENCES principal, command_key text NOT NULL,
    offer_id uuid NOT NULL, quantity integer NOT NULL CHECK(quantity=1),
    version integer NOT NULL CHECK(version>1), packed_at timestamptz NOT NULL,
    FOREIGN KEY(order_id,offer_id) REFERENCES order_line(order_id,offer_id),
    UNIQUE(actor_id,command_key)
);

CREATE FUNCTION check_shop_ready() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE current_version integer;
BEGIN
    SELECT p.fulfilment_version INTO current_version FROM purchase p JOIN partner_decision d ON d.order_id=p.id
        WHERE p.id=NEW.order_id AND p.state='confirmed' AND d.outcome='accepted' FOR UPDATE OF p;
    IF current_version IS NULL OR NEW.version<>current_version+1 OR NOT EXISTS (
        SELECT FROM partner_request r CROSS JOIN LATERAL m4_service_terms(r.site_id,r.seller_id) scope
        WHERE r.order_id=NEW.order_id AND r.offer_id=NEW.offer_id
        AND EXISTS (SELECT FROM m4_decision_offer(r.order_id,NEW.actor_id) o WHERE o.listed)
        AND EXISTS (SELECT FROM partner_free_stock v WHERE v.offer_id=r.offer_id AND v.units>=0))
    THEN RAISE EXCEPTION 'shop packing not authorized or not ready' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER shop_ready_guard BEFORE INSERT ON shop_ready FOR EACH ROW EXECUTE FUNCTION check_shop_ready();

CREATE FUNCTION check_shop_cutoff() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE target uuid;
BEGIN
    IF TG_TABLE_NAME='purchase' THEN target := NEW.id; ELSE target := NEW.order_id; END IF;
    IF EXISTS (SELECT FROM partner_request WHERE order_id=target)
       AND (EXISTS (SELECT FROM purchase WHERE id=target AND state IN ('packed','dispatched','delivered')))
           <> (EXISTS (SELECT FROM shop_ready WHERE order_id=target))
    THEN RAISE EXCEPTION 'shop packing cutoff mismatch' USING ERRCODE='23514'; END IF;
    IF EXISTS (SELECT FROM shop_ready k JOIN purchase p ON p.id=k.order_id
               WHERE k.order_id=target AND p.fulfilment_version<k.version)
    THEN RAISE EXCEPTION 'shop packing version mismatch' USING ERRCODE='23514'; END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER shop_ready_cutoff AFTER INSERT ON shop_ready DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION check_shop_cutoff();
CREATE CONSTRAINT TRIGGER purchase_shop_cutoff AFTER UPDATE OF state ON purchase DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION check_shop_cutoff();
