-- One factual shortage, not a replacement decision, release of claim or amended bill.
CREATE TABLE shop_shortage (
    order_id uuid PRIMARY KEY REFERENCES partner_request,
    actor_id uuid NOT NULL REFERENCES principal,
    command_key text NOT NULL,
    version integer NOT NULL CHECK (version>1),
    happened_at timestamptz NOT NULL,
    UNIQUE (actor_id,command_key)
);
CREATE VIEW shortage_hold AS SELECT order_id,version,happened_at FROM shop_shortage;

CREATE FUNCTION guard_shop_shortage() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM 1 FROM purchase WHERE id=NEW.order_id FOR UPDATE;
    IF NOT EXISTS (
        SELECT FROM purchase p JOIN partner_request r ON r.order_id=p.id
        JOIN m4_vendor_scope(NEW.actor_id) g ON g.seller_id=r.seller_id
        LEFT JOIN partner_decision d ON d.order_id=p.id
        WHERE p.id=NEW.order_id AND p.fulfilment_version+1=NEW.version
        AND ((p.state='received' AND d.order_id IS NULL AND NEW.happened_at<r.respond_by)
          OR (p.state IN ('confirmed','packed') AND d.outcome='accepted'))
        AND NOT EXISTS (SELECT FROM shop_release WHERE order_id=p.id)
    ) THEN RAISE EXCEPTION 'invalid shortage' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER shortage_guard BEFORE INSERT ON shop_shortage
    FOR EACH ROW EXECUTE FUNCTION guard_shop_shortage();

CREATE FUNCTION guard_shortage_progress() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    PERFORM 1 FROM purchase WHERE id=NEW.order_id FOR UPDATE;
    IF EXISTS (SELECT FROM shortage_hold WHERE order_id=NEW.order_id) THEN
        RAISE EXCEPTION 'shortage on hold' USING ERRCODE='23514';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER no_decision_on_hold BEFORE INSERT ON partner_decision
    FOR EACH ROW EXECUTE FUNCTION guard_shortage_progress();
CREATE TRIGGER no_packing_on_hold BEFORE INSERT ON shop_ready
    FOR EACH ROW EXECUTE FUNCTION guard_shortage_progress();
CREATE TRIGGER no_release_on_hold BEFORE INSERT ON shop_release
    FOR EACH ROW EXECUTE FUNCTION guard_shortage_progress();

-- The generation belongs to the exception, not a later collection or manager receipt.
CREATE TABLE followup_review (
    order_id uuid NOT NULL REFERENCES purchase,
    report_version integer NOT NULL,
    expected_version integer NOT NULL,
    actor_id uuid NOT NULL REFERENCES principal,
    reviewed_at timestamptz NOT NULL,
    command_key text NOT NULL,
    PRIMARY KEY(order_id,report_version),
    UNIQUE(actor_id,command_key)
);
CREATE VIEW active_report AS
SELECT h.order_id,h.version FROM shortage_hold h JOIN purchase p ON p.id=h.order_id
WHERE p.state IN ('received','confirmed','packed')
UNION ALL
SELECT t.order_id,f.version FROM delivery_task t
JOIN LATERAL (SELECT version FROM delivery_event e WHERE e.order_id=t.order_id
    AND (e.operation='fail' OR (e.operation='deliver' AND e.http_status=409 AND e.reason<>'payment_due'))
    ORDER BY e.version DESC LIMIT 1) f ON true
WHERE t.shop_order_id IS NOT NULL AND t.phase='failed';
