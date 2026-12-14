-- Existing tasks keep their packing FK via the generated godown key. A direct
-- task instead references this same order's immutable shop packing completion.
ALTER TABLE delivery_task
    ADD COLUMN shop_order_id uuid REFERENCES shop_ready(order_id),
    ADD CHECK (shop_order_id IS NULL OR shop_order_id=order_id),
    ADD COLUMN godown_order_id uuid GENERATED ALWAYS AS
        (CASE WHEN shop_order_id IS NULL THEN order_id END) STORED REFERENCES packing(order_id),
    DROP CONSTRAINT delivery_task_order_id_fkey,
    ADD FOREIGN KEY (order_id) REFERENCES purchase(id);

CREATE VIEW m4_dispatch_origin AS
    SELECT k.order_id, NULL::uuid AS shop_id, NULL::uuid AS offer_id, NULL::text AS pickup_label,
           NULL::text AS product_label, NULL::text AS pack_label
    FROM packing k JOIN purchase p ON p.id=k.order_id JOIN quote q ON q.id=p.quote_id
    JOIN site h ON h.id=q.site_id JOIN seller s ON s.id=h.seller_id AND s.own_stock
    WHERE k.phase='complete' AND NOT EXISTS (
        SELECT FROM seller_group g WHERE g.order_id=p.id AND g.seller_id<>s.id)
    UNION ALL
    SELECT r.order_id,r.seller_id,r.offer_id,g.issuer_label,l.product_label,l.pack_label
    FROM shop_ready k JOIN partner_request r ON r.order_id=k.order_id
    JOIN partner_decision d ON d.order_id=r.order_id AND d.outcome='accepted'
    JOIN order_line l ON l.order_id=r.order_id AND l.offer_id=k.offer_id AND l.seller_id=r.seller_id
    JOIN seller_group g ON g.id=l.group_id;

CREATE FUNCTION check_dispatch_origin() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM m4_dispatch_origin o JOIN purchase p ON p.id=o.order_id
        WHERE o.order_id=NEW.order_id AND p.state='packed'
          AND (o.shop_id IS NULL)=(NEW.shop_order_id IS NULL))
    THEN RAISE EXCEPTION 'not a packed route' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER dispatch_origin_guard BEFORE INSERT ON delivery_task FOR EACH ROW EXECUTE FUNCTION check_dispatch_origin();

-- The shop acknowledges the named rider for one specific assignment. A later
-- assignment (even back to the same rider) cannot reuse this release.
CREATE TABLE shop_release (
    order_id uuid NOT NULL REFERENCES shop_ready, assignment_version integer NOT NULL,
    rider_id uuid NOT NULL REFERENCES principal, actor_id uuid NOT NULL REFERENCES principal,
    command_key text NOT NULL, offer_id uuid NOT NULL, version integer NOT NULL,
    handed_at timestamptz NOT NULL,
    FOREIGN KEY(order_id,assignment_version) REFERENCES delivery_event(order_id,version),
    FOREIGN KEY(order_id,offer_id) REFERENCES order_line(order_id,offer_id),
    PRIMARY KEY(order_id,assignment_version), UNIQUE(actor_id,command_key)
);
CREATE VIEW m4_current_assignment AS
    SELECT DISTINCT ON (order_id) order_id,version,assigned_rider FROM delivery_event
    WHERE operation='assign' ORDER BY order_id,version DESC;

CREATE FUNCTION check_shop_release() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM purchase p JOIN delivery_task t ON t.shop_order_id=p.id
        JOIN m4_current_assignment a ON a.order_id=p.id AND a.assigned_rider=t.rider_id
        JOIN partner_request r ON r.order_id=p.id CROSS JOIN LATERAL m4_service_terms(r.site_id,r.seller_id) scope
        WHERE p.id=NEW.order_id AND p.state='packed' AND p.fulfilment_version+1=NEW.version
          AND r.offer_id=NEW.offer_id AND t.rider_id=NEW.rider_id AND a.version=NEW.assignment_version
          AND t.phase='assigned' AND t.holder_id IS NULL
          AND EXISTS (SELECT FROM m4_decision_offer(p.id,NEW.actor_id) o WHERE o.listed)
          AND EXISTS (SELECT FROM m2_live_grants(NEW.rider_id,'rider') g WHERE g.site_id=r.site_id)
        FOR UPDATE OF p)
    THEN RAISE EXCEPTION 'shop release not authorized' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER shop_release_guard BEFORE INSERT ON shop_release FOR EACH ROW EXECUTE FUNCTION check_shop_release();

-- A one-sided physical handover is not permission to hand the same parcel
-- to someone else. Resolve the receipt before reassigning a pending pickup.
CREATE FUNCTION guard_pending_shop_receipt() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT FROM shop_release h JOIN m4_current_assignment a
        ON a.order_id=h.order_id AND a.version=h.assignment_version WHERE a.order_id=OLD.order_id)
    THEN RAISE EXCEPTION 'awaiting rider receipt' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER keep_pending_shop_assignment BEFORE UPDATE OF rider_id ON delivery_task
    FOR EACH ROW WHEN (OLD.shop_order_id IS NOT NULL AND OLD.holder_id IS NULL AND NEW.rider_id<>OLD.rider_id)
    EXECUTE FUNCTION guard_pending_shop_receipt();

CREATE FUNCTION check_direct_pickup() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT FROM m4_current_assignment a JOIN shop_release h
        ON h.order_id=a.order_id AND h.assignment_version=a.version AND h.rider_id=a.assigned_rider
        WHERE a.order_id=NEW.order_id AND h.rider_id=NEW.holder_id AND NEW.rider_id=h.rider_id
        AND NEW.phase='in_transit' AND OLD.phase='assigned'
        AND EXISTS (SELECT FROM partner_request r JOIN m2_live_grants(NEW.rider_id,'rider') g
                    ON g.site_id=r.site_id WHERE r.order_id=a.order_id))
    THEN RAISE EXCEPTION 'missing shop transfer' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER direct_pickup_guard BEFORE UPDATE OF holder_id ON delivery_task FOR EACH ROW
    WHEN (OLD.shop_order_id IS NOT NULL AND OLD.holder_id IS NULL AND NEW.holder_id IS NOT NULL)
    EXECUTE FUNCTION check_direct_pickup();
