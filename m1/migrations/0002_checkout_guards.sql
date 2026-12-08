-- Fixed, parameterized locking reads: the caller needs EXECUTE, not UPDATE
-- on the identity/catalogue keys. No caller-supplied identifiers or SQL.
CREATE FUNCTION m1_checkout_customer(actor uuid)
RETURNS TABLE(id uuid, suspended boolean, prepaid_only boolean)
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT c.id,c.suspended,c.prepaid_only FROM public.customer c
    JOIN public.principal p ON p.id=c.principal_id WHERE p.id=actor AND p.enabled
    FOR SHARE OF p FOR NO KEY UPDATE OF c
$$;

CREATE FUNCTION m1_checkout_slot(slot_key uuid, site_key uuid)
RETURNS TABLE(active boolean, locality text, seller_id uuid, closed boolean,
              booked integer, capacity integer, starts_at timestamptz, ends_at timestamptz)
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT z.active,z.locality,t.seller_id,s.closed,s.booked,s.capacity,s.starts_at,s.ends_at
    FROM public.slot s JOIN public.zone z ON z.id=s.zone_id JOIN public.site t ON t.zone_id=z.id
    WHERE s.id=slot_key AND t.id=site_key FOR SHARE OF z,t FOR NO KEY UPDATE OF s
$$;

CREATE FUNCTION m1_checkout_items(cart_key uuid)
RETURNS TABLE(offer uuid, seller uuid, issuer text, own_stock boolean, label text,
              pack text, requires_expiry boolean, qty integer, price bigint, eligible boolean, listed boolean)
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT o.id,o.seller_id,s.label,s.own_stock,p.label,k.pack,k.requires_expiry,i.qty,
           o.unit_paise,o.eligible,o.listed
    FROM public.cart_item i JOIN public.offer o ON o.id=i.offer_id JOIN public.sku k ON k.id=o.sku_id
    JOIN public.product p ON p.id=k.product_id JOIN public.seller s ON s.id=o.seller_id
    WHERE i.cart_id=cart_key ORDER BY o.id FOR NO KEY UPDATE OF o FOR SHARE OF s,k,p
$$;
REVOKE ALL ON FUNCTION m1_checkout_customer(uuid), m1_checkout_slot(uuid,uuid),
    m1_checkout_items(uuid) FROM PUBLIC;

-- Quotes reference an immutable policy version. A new version is a new
-- row; therefore checkout need not lock the shared version for every order.
CREATE FUNCTION reject_policy_version_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'insert a new policy version' USING ERRCODE='23514', CONSTRAINT='immutable_policy_version';
END $$;
CREATE TRIGGER immutable_policy_version BEFORE UPDATE OF version ON policy
    FOR EACH ROW WHEN (OLD.version IS DISTINCT FROM NEW.version)
    EXECUTE FUNCTION reject_policy_version_change();

-- Scope columns make cross-zone quotes invalid even if a site or slot is
-- later edited. Backfill from the slot; inconsistent old data fails migration.
ALTER TABLE site ADD UNIQUE (id,zone_id);
ALTER TABLE slot ADD UNIQUE (id,zone_id);
ALTER TABLE quote ADD COLUMN zone_id uuid;
UPDATE quote q SET zone_id=s.zone_id FROM slot s WHERE s.id=q.slot_id;
ALTER TABLE quote ALTER COLUMN zone_id SET NOT NULL,
    ADD FOREIGN KEY (slot_id,zone_id) REFERENCES slot(id,zone_id),
    ADD FOREIGN KEY (site_id,zone_id) REFERENCES site(id,zone_id);

ALTER TABLE customer ADD UNIQUE (id,principal_id);
ALTER TABLE purchase ADD UNIQUE (id,customer_id);
ALTER TABLE command_result ADD COLUMN customer_id uuid;
UPDATE command_result r SET customer_id=p.customer_id FROM purchase p WHERE p.id=r.order_id;
ALTER TABLE command_result ALTER COLUMN customer_id SET NOT NULL,
    ADD FOREIGN KEY (order_id,customer_id) REFERENCES purchase(id,customer_id),
    ADD FOREIGN KEY (customer_id,actor_id) REFERENCES customer(id,principal_id);

-- M1's final write is the durable command result. It seals the initial bill;
-- a later feature must introduce its own revision/claim commands, not append
-- to R1. The service has no UPDATE/DELETE privileges on these fact tables.
CREATE FUNCTION guard_m1_insert() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    parent_order uuid;
BEGIN
    IF TG_TABLE_NAME='reservation' THEN
        SELECT order_id INTO STRICT parent_order FROM order_line WHERE id=NEW.line_id;
        IF NOT EXISTS (SELECT 1 FROM lot b, purchase p JOIN quote q ON q.id=p.quote_id
                       WHERE p.id=parent_order AND b.id=NEW.lot_id AND b.site_id=q.site_id)
        THEN RAISE EXCEPTION 'reservation site mismatch' USING ERRCODE='23514', CONSTRAINT='reservation_quote_site';
        END IF;
    ELSE
        parent_order := NEW.order_id;
    END IF;
    IF EXISTS (SELECT 1 FROM command_result WHERE order_id=parent_order)
    THEN RAISE EXCEPTION 'initial checkout already sealed' USING ERRCODE='23514', CONSTRAINT='initial_checkout_sealed';
    END IF;
    RETURN NULL;
END $$;
DO $$
DECLARE relation_name text;
BEGIN
    FOREACH relation_name IN ARRAY ARRAY['seller_group','order_line','revision','charge','reservation','tender','allocation']
    LOOP
        EXECUTE format('CREATE TRIGGER zz_guard_m1_insert AFTER INSERT ON %I FOR EACH ROW EXECUTE FUNCTION guard_m1_insert()', relation_name);
    END LOOP;
END $$;

CREATE FUNCTION require_m1_result() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM command_result WHERE order_id=NEW.id AND operation='submit')
    THEN RAISE EXCEPTION 'missing checkout result' USING ERRCODE='23514', CONSTRAINT='initial_checkout_result';
    END IF;
    RETURN NULL;
END $$;
CREATE CONSTRAINT TRIGGER require_m1_result AFTER INSERT ON purchase
    DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION require_m1_result();
