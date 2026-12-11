-- M3: one final delivery task for the original packed own-stock COD bill.
ALTER TABLE staff_grant DROP CONSTRAINT staff_grant_role_check,
    ADD CHECK (role IN ('manager','packer','rider'));
-- The existing manager-or-site constraint also requires a site for rider grants.
ALTER TABLE purchase DROP CONSTRAINT purchase_state_check,
    ADD CHECK (state IN ('received','confirmed','packed','dispatched','delivered','cancelled'));
ALTER TABLE tender DROP CONSTRAINT tender_state_check, ADD CHECK (state IN ('due','collected','cancelled'));

-- Optional fixture-only doorstep instructions. Never reconstruct historical
-- contact details from today's profile. The original quote already owns locality.
CREATE TABLE delivery_stop (
    order_id uuid PRIMARY KEY REFERENCES purchase,
    address text NOT NULL, landmark text NOT NULL, contact text NOT NULL
);
CREATE TABLE delivery_task (
    order_id uuid PRIMARY KEY REFERENCES packing(order_id),
    rider_id uuid NOT NULL REFERENCES principal,
    holder_id uuid REFERENCES principal,
    phase text NOT NULL CHECK (phase IN ('assigned','in_transit','failed','delivered')),
    delivered_at timestamptz,
    proof_id uuid UNIQUE, proof_nonce uuid, proof_expires timestamptz,
    window_start timestamptz, wrong_attempts integer NOT NULL DEFAULT 0 CHECK (wrong_attempts>=0),
    issues integer NOT NULL DEFAULT 0 CHECK (issues>=0),
    CHECK (proof_nonce IS NULL OR (proof_id IS NOT NULL AND proof_expires IS NOT NULL)),
    CHECK ((phase='delivered')=(delivered_at IS NOT NULL)),
    CHECK (phase<>'delivered' OR (holder_id IS NULL AND proof_nonce IS NULL)),
    CHECK (phase NOT IN ('in_transit','failed') OR (holder_id IS NOT NULL AND holder_id=rider_id))
);
CREATE INDEX delivery_active_queue ON delivery_task(rider_id,order_id) WHERE phase<>'delivered';

CREATE TABLE cod_collection (
    ref uuid PRIMARY KEY, order_id uuid NOT NULL REFERENCES delivery_task,
    rider_id uuid NOT NULL REFERENCES principal,
    amount_paise bigint NOT NULL CHECK(amount_paise>0), collected_at timestamptz NOT NULL
);
CREATE INDEX cod_order ON cod_collection(order_id);
CREATE INDEX cod_rider ON cod_collection(rider_id,ref);
CREATE TABLE cash_ack (
    ref uuid PRIMARY KEY, collection_ref uuid NOT NULL REFERENCES cod_collection,
    manager_id uuid NOT NULL REFERENCES principal, actual_paise bigint NOT NULL CHECK(actual_paise>=0),
    received_at timestamptz NOT NULL
);
CREATE INDEX cash_ack_collection ON cash_ack(collection_ref);

-- One event per committed effect or definitive failed proof. No raw OTP,
-- verifier, phone, address or request body in the log or replay projection.
CREATE TABLE delivery_event (
    actor_id uuid NOT NULL REFERENCES principal, operation text NOT NULL,
    command_key text NOT NULL, input_digest text NOT NULL,
    order_id uuid NOT NULL REFERENCES delivery_task, version integer NOT NULL,
    happened_at timestamptz NOT NULL, reason text NOT NULL,
    previous_rider uuid REFERENCES principal, assigned_rider uuid NOT NULL REFERENCES principal,
    previous_holder uuid REFERENCES principal, holder_id uuid REFERENCES principal,
    collection_ref uuid REFERENCES cod_collection, handover_ref uuid REFERENCES cash_ack,
    proof_id uuid, http_status integer NOT NULL, acknowledgement jsonb NOT NULL,
    PRIMARY KEY(actor_id,operation,command_key), UNIQUE(order_id,version)
);

-- The purchase is also the finance guard. A collection belongs to the
-- actual current holder, not whoever happens to be assigned at shift close.
CREATE FUNCTION check_cod_collection() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE due bigint;
BEGIN
    SELECT t.expected_paise INTO due FROM purchase p JOIN tender t ON t.order_id=p.id
      JOIN delivery_task d ON d.order_id=p.id WHERE p.id=NEW.order_id AND p.state='dispatched'
      AND d.rider_id=NEW.rider_id AND d.holder_id=NEW.rider_id AND d.phase IN ('in_transit','failed')
      AND t.method='cod' AND t.state='due' FOR UPDATE OF p;
    IF NOT FOUND OR NEW.amount_paise+(SELECT coalesce(sum(amount_paise),0) FROM cod_collection WHERE order_id=NEW.order_id)>due
    THEN RAISE EXCEPTION 'invalid COD receipt' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER cod_collection_guard BEFORE INSERT ON cod_collection
    FOR EACH ROW EXECUTE FUNCTION check_cod_collection();

CREATE FUNCTION check_cod_ack() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE receipt cod_collection%ROWTYPE;
BEGIN
    SELECT c.* INTO STRICT receipt FROM cod_collection c JOIN purchase p ON p.id=c.order_id
      WHERE c.ref=NEW.collection_ref FOR UPDATE OF p;
    IF receipt.rider_id=NEW.manager_id OR NOT EXISTS (
        SELECT 1 FROM purchase p JOIN quote q ON q.id=p.quote_id
        JOIN m2_live_grants(NEW.manager_id,'manager') g ON g.zone_id=q.zone_id
          AND (g.site_id IS NULL OR g.site_id=q.site_id) WHERE p.id=receipt.order_id)
      OR (SELECT coalesce(sum(actual_paise),0) FROM cash_ack WHERE collection_ref=receipt.ref)>=receipt.amount_paise
    THEN RAISE EXCEPTION 'invalid manager receipt' USING ERRCODE='23514'; END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER cod_ack_guard BEFORE INSERT ON cash_ack FOR EACH ROW EXECUTE FUNCTION check_cod_ack();

CREATE FUNCTION check_cod_delivery() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM purchase p JOIN tender t ON t.order_id=p.id
        JOIN delivery_event e ON e.order_id=p.id AND e.version=p.fulfilment_version
        WHERE p.id=NEW.order_id AND p.state='delivered' AND t.state='collected'
          AND e.operation='deliver' AND e.reason='delivered' AND e.actor_id=NEW.rider_id
          AND e.proof_id=NEW.proof_id AND OLD.proof_id=NEW.proof_id AND OLD.proof_nonce IS NOT NULL
          AND OLD.proof_expires>NEW.delivered_at AND OLD.holder_id=NEW.rider_id AND OLD.phase='in_transit'
          AND t.expected_paise=(SELECT sum(amount_paise) FROM cod_collection WHERE order_id=p.id))
    THEN RAISE EXCEPTION 'delivery evidence incomplete' USING ERRCODE='23514'; END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER cod_delivery_guard AFTER UPDATE OF phase ON delivery_task
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.phase='delivered' AND OLD.phase<>'delivered')
    EXECUTE FUNCTION check_cod_delivery();

CREATE FUNCTION preserve_completed_task() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'delivered task is final' USING ERRCODE='23514';
END $$;
CREATE TRIGGER delivery_is_final BEFORE UPDATE ON delivery_task
    FOR EACH ROW WHEN (OLD.phase='delivered')
    EXECUTE FUNCTION preserve_completed_task();

-- Also guard the *purchase* side: updating only its status must not skip
-- the deferred check on the task transition. Checkout cannot start delivered.
CREATE FUNCTION check_purchase_delivery() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM delivery_task d JOIN delivery_event e ON e.order_id=d.order_id
        WHERE d.order_id=NEW.id AND d.phase='delivered' AND e.operation='deliver'
          AND e.reason='delivered' AND e.actor_id=d.rider_id AND e.proof_id=d.proof_id)
    THEN RAISE EXCEPTION 'purchase lacks delivery proof' USING ERRCODE='23514'; END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER purchase_delivery_guard AFTER INSERT OR UPDATE OF state ON purchase
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW WHEN (NEW.state='delivered')
    EXECUTE FUNCTION check_purchase_delivery();
CREATE TRIGGER delivered_purchase_is_final BEFORE UPDATE OF state ON purchase
    FOR EACH ROW WHEN (OLD.state='delivered' AND NEW.state<>OLD.state)
    EXECUTE FUNCTION preserve_completed_task();
CREATE TRIGGER delivery_starts_assigned BEFORE INSERT ON delivery_task
    FOR EACH ROW WHEN (NEW.phase<>'assigned' OR NEW.holder_id IS NOT NULL)
    EXECUTE FUNCTION preserve_completed_task();
