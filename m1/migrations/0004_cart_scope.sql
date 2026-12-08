-- Old M1 carts may have no known site. Validate the known-site subset
-- without guessing old scope or dropping historical lines or quotes.
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM quote q JOIN cart c ON c.id=q.cart_id
               WHERE c.site_id IS NOT NULL AND q.site_id<>c.site_id)
       OR EXISTS (SELECT 1 FROM cart_item i JOIN cart c ON c.id=i.cart_id
                  JOIN site s ON s.id=c.site_id JOIN offer o ON o.id=i.offer_id
                  WHERE s.seller_id<>o.seller_id)
    THEN RAISE EXCEPTION 'inconsistent existing bound-cart scope' USING ERRCODE='23514';
    END IF;
END $$;

-- Only insert/line edits are granted to the shopping role. Parent site and
-- seller identity are not writable by it. Current listing and availability
-- remain command checks: stale lines must still be readable and removable.
CREATE FUNCTION check_bound_cart_scope() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
    bound_site uuid;
BEGIN
    SELECT site_id INTO STRICT bound_site FROM cart WHERE id=NEW.cart_id FOR SHARE;
    IF bound_site IS NULL THEN RETURN NULL; END IF;
    IF TG_TABLE_NAME='quote' THEN
        IF NEW.site_id<>bound_site THEN
            RAISE EXCEPTION 'quote outside cart site' USING ERRCODE='23514', CONSTRAINT='quote_cart_site_scope';
        END IF;
    ELSIF NOT EXISTS (SELECT 1 FROM site s JOIN offer o ON o.seller_id=s.seller_id
                      WHERE s.id=bound_site AND o.id=NEW.offer_id) THEN
        RAISE EXCEPTION 'offer outside cart seller' USING ERRCODE='23514', CONSTRAINT='cart_item_seller_scope';
    END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER zz_quote_cart_scope AFTER INSERT OR UPDATE OF site_id,cart_id ON quote
    FOR EACH ROW EXECUTE FUNCTION check_bound_cart_scope();
CREATE TRIGGER zz_item_cart_scope AFTER INSERT OR UPDATE OF offer_id,cart_id ON cart_item
    FOR EACH ROW EXECUTE FUNCTION check_bound_cart_scope();
