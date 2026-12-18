CREATE FUNCTION m6_owner_stop(target uuid,actor uuid) RETURNS TABLE(customer_id uuid,address_id uuid,version integer,site_id uuid,locality text,sealed bytea)
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
    SELECT a.customer_id,a.address_id,a.version,a.site_id,a.locality,a.sealed FROM public.purchase p JOIN public.quote_destination a ON a.quote_id=p.quote_id
    JOIN public.customer c ON c.id=p.customer_id JOIN public.principal u ON u.id=c.principal_id AND u.enabled
    WHERE p.id=target AND u.id=actor
$$;
CREATE FUNCTION m6_rider_destination(target uuid,actor uuid) RETURNS TABLE(customer_id uuid,address_id uuid,version integer,site_id uuid,locality text,sealed bytea)
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
    SELECT a.customer_id,a.address_id,a.version,a.site_id,a.locality,a.sealed FROM public.purchase p JOIN public.quote_destination a ON a.quote_id=p.quote_id
    JOIN public.delivery_task t ON t.order_id=p.id
    WHERE p.id=target AND p.state='dispatched' AND t.phase='in_transit' AND t.rider_id=actor AND t.holder_id=actor
      AND EXISTS (SELECT FROM public.m2_live_grants(actor,'rider') g WHERE g.site_id=a.site_id)
$$;
REVOKE ALL ON FUNCTION m6_owner_stop(uuid,uuid),m6_rider_destination(uuid,uuid) FROM PUBLIC;
