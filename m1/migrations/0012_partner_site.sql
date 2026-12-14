-- Explicit synthetic service configuration, never inferred from a shared zone.
CREATE TABLE partner_site (
    site_id uuid NOT NULL REFERENCES site, seller_id uuid NOT NULL REFERENCES seller,
    active boolean NOT NULL, prep_minutes integer NOT NULL CHECK (prep_minutes BETWEEN 1 AND 1440),
    response_minutes integer NOT NULL CHECK (response_minutes BETWEEN 1 AND 1440),
    PRIMARY KEY (site_id,seller_id)
);
CREATE FUNCTION m4_service_terms(target_site uuid, shop uuid)
RETURNS TABLE(prep_minutes integer,response_minutes integer)
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
    SELECT a.prep_minutes,a.response_minutes FROM public.partner_site a
    JOIN public.site t ON t.id=a.site_id JOIN public.zone z ON z.id=t.zone_id
    JOIN public.seller h ON h.id=t.seller_id AND h.own_stock
    JOIN public.seller s ON s.id=a.seller_id AND NOT s.own_stock
    WHERE a.active AND z.active AND a.site_id=target_site AND a.seller_id=shop
    FOR SHARE OF a,t,z,h,s
$$;
REVOKE ALL ON FUNCTION m4_service_terms(uuid,uuid) FROM PUBLIC;
