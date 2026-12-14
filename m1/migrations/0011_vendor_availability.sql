-- An indicative quantity is a shop report, not a godown lot or a claim.
CREATE TABLE vendor_grant (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    principal_id uuid NOT NULL REFERENCES principal,
    seller_id uuid NOT NULL REFERENCES seller,
    ended_at timestamptz,
    UNIQUE (id, principal_id, seller_id)
);
CREATE UNIQUE INDEX live_vendor_grant ON vendor_grant(principal_id, seller_id)
    WHERE ended_at IS NULL;

CREATE TABLE vendor_availability_event (
    offer_id uuid NOT NULL, seller_id uuid NOT NULL, version bigint NOT NULL CHECK (version > 0),
    quantity integer NOT NULL CHECK (quantity >= 0),
    grant_id uuid NOT NULL, actor_id uuid NOT NULL, command_key text NOT NULL,
    reported_at timestamptz NOT NULL,
    PRIMARY KEY (offer_id, version), UNIQUE (actor_id, command_key),
    FOREIGN KEY (offer_id, seller_id) REFERENCES offer(id, seller_id),
    FOREIGN KEY (grant_id, actor_id, seller_id) REFERENCES vendor_grant(id, principal_id, seller_id)
);

-- Lock current authority without giving the runtime UPDATE on grants or sellers.
CREATE FUNCTION m4_vendor_scope(actor uuid)
RETURNS TABLE(grant_id uuid, seller_id uuid) LANGUAGE sql SECURITY DEFINER
SET search_path=pg_catalog,pg_temp AS $$
    SELECT g.id,g.seller_id FROM public.vendor_grant g
    JOIN public.principal p ON p.id=g.principal_id
    JOIN public.seller s ON s.id=g.seller_id
    WHERE p.id=actor AND p.enabled AND g.ended_at IS NULL AND NOT s.own_stock
    ORDER BY g.id FOR SHARE OF p,g,s
$$;

-- Lock even before the first report exists. Delisting and rival reports serialize here.
CREATE FUNCTION m4_lock_vendor_offer(target uuid, actor uuid)
RETURNS TABLE(id uuid, seller_id uuid, grant_id uuid) LANGUAGE sql SECURITY DEFINER
SET search_path=pg_catalog,pg_temp AS $$
    SELECT o.id,o.seller_id,g.grant_id FROM public.offer o JOIN public.m4_vendor_scope(actor) g
      ON g.seller_id=o.seller_id
    WHERE o.id=target AND o.listed FOR NO KEY UPDATE OF o
$$;
REVOKE ALL ON FUNCTION m4_vendor_scope(uuid), m4_lock_vendor_offer(uuid,uuid) FROM PUBLIC;
