-- Forward migration 0027 (N1B-05): snapshot non-blank sku.variant into the line description
-- issued at quote/checkout time so identical-price variants (e.g. Neem vs Mint) stay distinct
-- in customer review, order_line, vendor requests, packing and pickup.
-- Historical quote.terms and order_line rows are never rewritten.

CREATE OR REPLACE FUNCTION m1_checkout_items(cart_key uuid)
RETURNS TABLE(offer uuid, seller uuid, issuer text, own_stock boolean, label text,
              pack text, requires_expiry boolean, qty integer, price bigint, eligible boolean, listed boolean)
LANGUAGE sql SECURITY DEFINER SET search_path = pg_catalog, pg_temp AS $$
    SELECT o.id,o.seller_id,s.label,s.own_stock,
           CASE WHEN nullif(btrim(k.variant),'') IS NULL THEN p.label
                ELSE p.label || ' (' || btrim(k.variant) || ')' END,
           k.pack,k.requires_expiry,i.qty,o.unit_paise,o.eligible,o.listed
    FROM public.cart_item i JOIN public.offer o ON o.id=i.offer_id JOIN public.sku k ON k.id=o.sku_id
    JOIN public.product p ON p.id=k.product_id JOIN public.seller s ON s.id=o.seller_id
    WHERE i.cart_id=cart_key ORDER BY o.id FOR NO KEY UPDATE OF o FOR SHARE OF s,k,p
$$;
REVOKE ALL ON FUNCTION m1_checkout_items(uuid) FROM PUBLIC;
