-- Only the fixed, scoped projection is granted to the disposable runtime.
-- The API has already locked this purchase and rechecked current assignment.
CREATE FUNCTION m3_delivery_stop(target uuid, actor uuid)
RETURNS TABLE(address text, landmark text, contact text)
LANGUAGE sql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
    SELECT s.address,s.landmark,s.contact
    FROM public.delivery_stop s JOIN public.delivery_task d ON d.order_id=s.order_id
    JOIN public.purchase p ON p.id=d.order_id JOIN public.quote q ON q.id=p.quote_id
    WHERE s.order_id=target AND p.state='dispatched' AND d.phase='in_transit'
      AND d.rider_id=actor AND d.holder_id=actor AND EXISTS (
          SELECT 1 FROM public.m2_live_grants(actor,'rider') g WHERE g.site_id=q.site_id
      )
$$;
REVOKE ALL ON FUNCTION m3_delivery_stop(uuid,uuid) FROM PUBLIC;
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname='ode_checkout') THEN
        REVOKE SELECT ON delivery_stop FROM ode_checkout;
        GRANT EXECUTE ON FUNCTION m3_delivery_stop(uuid,uuid) TO ode_checkout;
    END IF;
END $$;
