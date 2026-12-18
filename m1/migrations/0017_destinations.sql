-- Precise directions/contact are encrypted by the service before SQL. Locality is a service zone label.
CREATE TABLE customer_destination (
    id uuid PRIMARY KEY, customer_id uuid NOT NULL REFERENCES customer,
    site_id uuid NOT NULL REFERENCES site, locality text NOT NULL,
    version integer NOT NULL CHECK(version>0), saved boolean NOT NULL, sealed bytea NOT NULL
);
CREATE INDEX customer_destination_book ON customer_destination(customer_id,id) WHERE saved;
ALTER TABLE quote ADD UNIQUE(id,customer_id,site_id,locality),
    ADD COLUMN destination_id uuid, ADD COLUMN destination_version integer CHECK(destination_version>0),
    ADD CHECK ((destination_id IS NULL)=(destination_version IS NULL));
CREATE TABLE quote_destination (
    quote_id uuid PRIMARY KEY, customer_id uuid NOT NULL, site_id uuid NOT NULL, locality text NOT NULL,
    address_id uuid NOT NULL, version integer NOT NULL, sealed bytea NOT NULL,
    FOREIGN KEY(quote_id,customer_id,site_id,locality) REFERENCES quote(id,customer_id,site_id,locality)
);
CREATE FUNCTION m5_my_destinations(actor uuid, target uuid, cursor_id uuid)
RETURNS SETOF customer_destination LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
    SELECT a.* FROM public.customer_destination a JOIN public.customer c ON c.id=a.customer_id
    JOIN public.principal p ON p.id=c.principal_id AND p.enabled WHERE p.id=actor
      AND ((target IS NULL AND a.saved) OR a.id=target) AND (cursor_id IS NULL OR a.id>cursor_id)
    ORDER BY a.id LIMIT 51
$$;
CREATE FUNCTION m5_write_destination(actor uuid,target uuid,expected integer,site_key uuid,
                                      area text,remember boolean,payload bytea)
RETURNS integer LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
DECLARE owner_id uuid; result integer;
BEGIN
    SELECT id INTO owner_id FROM public.m1_checkout_customer(actor);
    IF owner_id IS NULL THEN RETURN NULL; END IF;
    PERFORM 1 FROM public.site t JOIN public.zone z ON z.id=t.zone_id
      JOIN public.seller s ON s.id=t.seller_id WHERE t.id=site_key AND z.active AND s.own_stock
      AND z.locality=area FOR SHARE OF t,z,s;
    IF NOT FOUND THEN RETURN -1; END IF;
    IF expected=0 THEN
        INSERT INTO public.customer_destination VALUES(target,owner_id,site_key,area,1,remember,payload)
            ON CONFLICT DO NOTHING RETURNING version INTO result;
    ELSE
        UPDATE public.customer_destination SET site_id=site_key,locality=area,saved=remember,sealed=payload,
            version=version+1 WHERE id=target AND customer_id=owner_id AND version=expected RETURNING version INTO result;
    END IF;
    RETURN result;
END $$;
-- Freeze during quote creation, never by attaching data to an already-issued quote/order.
CREATE FUNCTION m5_freeze_destination() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    INSERT INTO public.quote_destination
        SELECT NEW.id,a.customer_id,a.site_id,a.locality,a.id,a.version,a.sealed
        FROM public.customer_destination a
        WHERE a.id=NEW.destination_id AND a.version=NEW.destination_version AND a.customer_id=NEW.customer_id
          AND a.site_id=NEW.site_id AND a.locality=NEW.locality FOR SHARE OF a;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'destination mismatch' USING ERRCODE='23514',CONSTRAINT='quote_destination_match';
    END IF;
    RETURN NEW;
END $$;
CREATE TRIGGER quote_freezes_destination AFTER INSERT ON quote FOR EACH ROW
    WHEN(NEW.destination_id IS NOT NULL) EXECUTE FUNCTION m5_freeze_destination();

CREATE FUNCTION m5_immutable_destination() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'immutable destination' USING ERRCODE='23514';
END $$;
CREATE TRIGGER immutable_stop BEFORE UPDATE OR DELETE ON quote_destination FOR EACH ROW
    EXECUTE FUNCTION m5_immutable_destination();
CREATE TRIGGER immutable_order_quote BEFORE UPDATE OF quote_id ON purchase FOR EACH ROW
    WHEN(NEW.quote_id<>OLD.quote_id) EXECUTE FUNCTION m5_immutable_destination();
CREATE FUNCTION m5_has_destination(actor uuid,qid uuid) RETURNS boolean LANGUAGE sql SECURITY DEFINER
SET search_path=pg_catalog,pg_temp AS $$
    SELECT EXISTS (SELECT FROM public.quote_destination a JOIN public.customer c ON c.id=a.customer_id
       JOIN public.principal p ON p.id=c.principal_id AND p.enabled WHERE a.quote_id=qid AND p.id=actor)
$$;
CREATE FUNCTION m5_remove_destination(actor uuid,target uuid,expected integer) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
BEGIN
    DELETE FROM public.customer_destination a WHERE a.id=target AND a.version=expected
       AND a.customer_id IN (SELECT id FROM public.m1_checkout_customer(actor));
    RETURN FOUND;
END $$;
CREATE FUNCTION m5_owner_stop(target uuid,actor uuid) RETURNS TABLE(locality text,sealed bytea)
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
    SELECT a.locality,a.sealed FROM public.purchase p JOIN public.quote_destination a ON a.quote_id=p.quote_id
    JOIN public.customer c ON c.id=p.customer_id JOIN public.principal u ON u.id=c.principal_id AND u.enabled
    WHERE p.id=target AND u.id=actor
$$;
CREATE FUNCTION m5_rider_destination(target uuid,actor uuid) RETURNS TABLE(sealed bytea)
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
    SELECT a.sealed FROM public.purchase p JOIN public.quote_destination a ON a.quote_id=p.quote_id
    JOIN public.delivery_task t ON t.order_id=p.id
    WHERE p.id=target AND p.state='dispatched' AND t.phase='in_transit' AND t.rider_id=actor AND t.holder_id=actor
      AND EXISTS (SELECT FROM public.m2_live_grants(actor,'rider') g WHERE g.site_id=a.site_id)
$$;
REVOKE ALL ON FUNCTION m5_my_destinations(uuid,uuid,uuid),m5_write_destination(uuid,uuid,integer,uuid,text,boolean,bytea),
    m5_has_destination(uuid,uuid),m5_remove_destination(uuid,uuid,integer),m5_owner_stop(uuid,uuid),m5_rider_destination(uuid,uuid) FROM PUBLIC;
