-- Existing cart rows remain readable/removable. Validate every new quantity write,
-- including the UPDATE arm of an upsert. Do not silently repair a historical cart.
CREATE OR REPLACE FUNCTION check_bound_cart_scope() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE bound_site uuid;
BEGIN
    SELECT site_id INTO STRICT bound_site FROM cart WHERE id=NEW.cart_id FOR SHARE;
    IF TG_TABLE_NAME='quote' THEN
        IF bound_site IS NOT NULL AND NEW.site_id<>bound_site THEN
            RAISE EXCEPTION 'quote outside cart site' USING ERRCODE='23514', CONSTRAINT='quote_cart_site_scope';
        END IF;
    ELSIF NOT EXISTS (
        SELECT FROM offer o JOIN seller s ON s.id=o.seller_id WHERE o.id=NEW.offer_id AND (
            (s.own_stock AND (bound_site IS NULL OR EXISTS
                (SELECT FROM site t WHERE t.id=bound_site AND t.seller_id=s.id)))
            OR (NOT s.own_stock AND NEW.qty=1 AND EXISTS
                (SELECT FROM m4_service_terms(bound_site,s.id)))))
    THEN RAISE EXCEPTION 'offer or quantity outside cart scope' USING ERRCODE='23514', CONSTRAINT='cart_item_seller_scope';
    END IF;
    RETURN NULL;
END $$;
DROP TRIGGER zz_item_cart_scope ON cart_item;
CREATE TRIGGER zz_item_cart_scope AFTER INSERT OR UPDATE OF offer_id,cart_id,qty ON cart_item
    FOR EACH ROW EXECUTE FUNCTION check_bound_cart_scope();

ALTER TABLE partner_decision ADD COLUMN hold_detail text
    CHECK (hold_detail IS NULL OR (outcome='stock_shortage'
           AND hold_detail IN ('service_withdrawn','offer_unlisted')));
