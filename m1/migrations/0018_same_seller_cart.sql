-- Serialize edits of a single cart, including direct quantity updates and upserts.
CREATE OR REPLACE FUNCTION check_bound_cart_scope() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE bound_site uuid;
BEGIN
    SELECT site_id INTO STRICT bound_site FROM cart WHERE id=NEW.cart_id FOR NO KEY UPDATE;
    IF TG_TABLE_NAME='quote' THEN
        IF bound_site IS NOT NULL AND NEW.site_id<>bound_site THEN
            RAISE EXCEPTION 'quote outside cart site' USING ERRCODE='23514', CONSTRAINT='quote_cart_site_scope';
        END IF;
    ELSIF NOT EXISTS (
        SELECT FROM offer o JOIN seller s ON s.id=o.seller_id WHERE o.id=NEW.offer_id AND (
            (s.own_stock AND (bound_site IS NULL OR EXISTS
                (SELECT FROM site t WHERE t.id=bound_site AND t.seller_id=s.id)))
            OR (NOT s.own_stock AND EXISTS (SELECT FROM partner_availability a WHERE a.offer_id=o.id AND a.units>=NEW.qty) AND EXISTS
                (SELECT FROM m4_service_terms(bound_site,s.id)))))
    THEN RAISE EXCEPTION 'offer or quantity outside cart scope' USING ERRCODE='23514', CONSTRAINT='cart_item_seller_scope';
    END IF;
    IF TG_TABLE_NAME='cart_item' THEN
        IF EXISTS (SELECT FROM cart_item i JOIN offer existing ON existing.id=i.offer_id
            JOIN offer incoming ON incoming.id=NEW.offer_id
            WHERE i.cart_id=NEW.cart_id AND existing.seller_id<>incoming.seller_id)
        THEN RAISE EXCEPTION 'one seller per cart' USING ERRCODE='23514'; END IF;
    END IF;
    RETURN NULL;
END $$;
