-- The M1 names match the logical dictionary; no later payment or staff tables.
CREATE TABLE principal (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), enabled boolean NOT NULL DEFAULT true
);
CREATE TABLE customer (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), principal_id uuid NOT NULL UNIQUE REFERENCES principal,
    suspended boolean NOT NULL DEFAULT false, prepaid_only boolean NOT NULL DEFAULT false
);
CREATE TABLE zone (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), active boolean NOT NULL DEFAULT true,
    locality text NOT NULL DEFAULT 'synthetic-ode'
);
CREATE TABLE seller (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), label text NOT NULL, own_stock boolean NOT NULL
);
CREATE TABLE site (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), zone_id uuid NOT NULL REFERENCES zone,
    seller_id uuid NOT NULL REFERENCES seller
);
CREATE TABLE product (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), label text NOT NULL);
CREATE TABLE sku (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), product_id uuid NOT NULL REFERENCES product,
    pack text NOT NULL, requires_expiry boolean NOT NULL
);
CREATE TABLE offer (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), sku_id uuid NOT NULL REFERENCES sku,
    seller_id uuid NOT NULL REFERENCES seller, listed boolean NOT NULL DEFAULT true,
    unit_paise bigint NOT NULL CHECK (unit_paise > 0), eligible boolean NOT NULL,
    UNIQUE (sku_id, seller_id), UNIQUE (id, seller_id)
);
CREATE TABLE lot (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), offer_id uuid NOT NULL REFERENCES offer,
    site_id uuid NOT NULL REFERENCES site, expiry date, cleared integer NOT NULL CHECK (cleared >= 0),
    held integer NOT NULL DEFAULT 0 CHECK (held BETWEEN 0 AND cleared),
    quarantine integer NOT NULL DEFAULT 0 CHECK (quarantine >= 0), UNIQUE (id, offer_id)
);
CREATE INDEX lot_pick ON lot(offer_id, site_id, expiry, id);
CREATE TABLE policy (id uuid PRIMARY KEY DEFAULT gen_random_uuid(), version text NOT NULL UNIQUE);
CREATE TABLE slot (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), zone_id uuid NOT NULL REFERENCES zone,
    starts_at timestamptz NOT NULL, ends_at timestamptz NOT NULL CHECK (ends_at > starts_at),
    capacity integer NOT NULL CHECK (capacity >= 0), booked integer NOT NULL DEFAULT 0 CHECK (booked BETWEEN 0 AND capacity),
    closed boolean NOT NULL DEFAULT false
);
CREATE TABLE cart (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), customer_id uuid NOT NULL REFERENCES customer,
    version integer NOT NULL CHECK (version > 0), consumed boolean NOT NULL DEFAULT false,
    UNIQUE (id, customer_id)
);
CREATE TABLE cart_item (
    cart_id uuid NOT NULL REFERENCES cart, offer_id uuid NOT NULL REFERENCES offer,
    qty integer NOT NULL CHECK (qty > 0), PRIMARY KEY(cart_id, offer_id)
);
CREATE TABLE quote (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), customer_id uuid NOT NULL REFERENCES customer,
    cart_id uuid NOT NULL, cart_version integer NOT NULL, policy_id uuid NOT NULL REFERENCES policy,
    slot_id uuid NOT NULL REFERENCES slot, site_id uuid NOT NULL REFERENCES site,
    terms jsonb NOT NULL, locality text NOT NULL, expires_at timestamptz NOT NULL, eta timestamptz NOT NULL,
    FOREIGN KEY (cart_id, customer_id) REFERENCES cart(id, customer_id), UNIQUE(id, customer_id, slot_id)
);
CREATE TABLE purchase (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), quote_id uuid NOT NULL UNIQUE,
    customer_id uuid NOT NULL REFERENCES customer, slot_id uuid NOT NULL REFERENCES slot,
    effective_revision_id uuid NOT NULL, state text NOT NULL CHECK (state IN ('received','delivered','cancelled')),
    FOREIGN KEY (quote_id, customer_id, slot_id) REFERENCES quote(id, customer_id, slot_id)
);
CREATE INDEX purchase_active ON purchase(customer_id) WHERE state='received';
CREATE TABLE seller_group (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), order_id uuid NOT NULL REFERENCES purchase,
    seller_id uuid NOT NULL REFERENCES seller, issuer_label text NOT NULL,
    UNIQUE(order_id,seller_id), UNIQUE(id,seller_id,order_id)
);
CREATE TABLE order_line (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), group_id uuid NOT NULL, order_id uuid NOT NULL,
    offer_id uuid NOT NULL, seller_id uuid NOT NULL, product_label text NOT NULL, pack_label text NOT NULL,
    FOREIGN KEY (group_id,seller_id,order_id) REFERENCES seller_group(id,seller_id,order_id),
    FOREIGN KEY (offer_id,seller_id) REFERENCES offer(id,seller_id),
    UNIQUE(order_id,offer_id), UNIQUE(id,order_id), UNIQUE(id,offer_id)
);
CREATE TABLE revision (
    id uuid PRIMARY KEY, order_id uuid NOT NULL REFERENCES purchase,
    seq integer NOT NULL CHECK (seq=1), total_paise bigint NOT NULL CHECK (total_paise >= 0),
    UNIQUE(order_id,seq), UNIQUE(id,order_id)
);
ALTER TABLE purchase ADD FOREIGN KEY (effective_revision_id,id)
    REFERENCES revision(id,order_id) DEFERRABLE INITIALLY DEFERRED;
CREATE TABLE charge (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), order_id uuid NOT NULL, revision_id uuid NOT NULL,
    line_id uuid, kind text NOT NULL, qty integer NOT NULL CHECK (qty>0),
    unit_paise bigint NOT NULL CHECK (unit_paise>=0), net_paise bigint NOT NULL CHECK(net_paise=qty*unit_paise),
    eligible boolean NOT NULL,
    FOREIGN KEY(revision_id,order_id) REFERENCES revision(id,order_id),
    FOREIGN KEY(line_id,order_id) REFERENCES order_line(id,order_id),
    CHECK ((kind='goods' AND line_id IS NOT NULL) OR (kind='fee' AND line_id IS NULL AND qty=1 AND NOT eligible)),
    UNIQUE(revision_id,line_id), UNIQUE(id,order_id)
);
CREATE UNIQUE INDEX one_fee ON charge(revision_id) WHERE kind='fee';
CREATE TABLE reservation (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), line_id uuid NOT NULL, lot_id uuid NOT NULL,
    offer_id uuid NOT NULL, qty integer NOT NULL CHECK(qty>0),
    FOREIGN KEY(line_id,offer_id) REFERENCES order_line(id,offer_id),
    FOREIGN KEY(lot_id,offer_id) REFERENCES lot(id,offer_id), UNIQUE(line_id,lot_id)
);
CREATE TABLE tender (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(), order_id uuid NOT NULL UNIQUE REFERENCES purchase,
    method text NOT NULL CHECK(method='cod'), state text NOT NULL CHECK(state='due'),
    expected_paise bigint NOT NULL CHECK(expected_paise>0), UNIQUE(id,order_id)
);
CREATE TABLE allocation (
    charge_id uuid NOT NULL, tender_id uuid NOT NULL, order_id uuid NOT NULL,
    amount_paise bigint NOT NULL CHECK(amount_paise>0), PRIMARY KEY(charge_id,tender_id),
    FOREIGN KEY(charge_id,order_id) REFERENCES charge(id,order_id),
    FOREIGN KEY(tender_id,order_id) REFERENCES tender(id,order_id)
);
CREATE TABLE command_result (
    actor_id uuid NOT NULL REFERENCES principal, operation text NOT NULL, client_key text NOT NULL,
    input_digest text NOT NULL, order_id uuid NOT NULL UNIQUE REFERENCES purchase,
    response jsonb NOT NULL, PRIMARY KEY(actor_id,operation,client_key)
);

-- Validate set-wide facts against the accepted snapshot after all M1 writes exist.
CREATE FUNCTION check_initial_bill() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    bill_total bigint;
    quoted jsonb;
BEGIN
    SELECT total_paise INTO STRICT bill_total FROM revision
      WHERE id=NEW.effective_revision_id AND order_id=NEW.id;
    SELECT terms INTO STRICT quoted FROM quote WHERE id=NEW.quote_id;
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
                      (SELECT sum(r.qty) FROM reservation r WHERE r.line_id=l.id) AS reserved
                      FROM order_line l LEFT JOIN charge c ON c.line_id=l.id
                      WHERE l.order_id=NEW.id) AS actual ON actual.offer_id=q.offer
           WHERE q.offer IS NULL OR actual.offer_id IS NULL OR q.qty IS DISTINCT FROM actual.qty
              OR q.price IS DISTINCT FROM actual.unit_paise OR q.qty IS DISTINCT FROM actual.reserved
       )
    THEN RAISE EXCEPTION 'incomplete checkout' USING ERRCODE='23514'; END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER initial_bill_complete AFTER INSERT ON purchase
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_initial_bill();
