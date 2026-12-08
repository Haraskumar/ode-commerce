-- Public display/search fields. Older offers remain readable without fabricating an MRP or image.
ALTER TABLE product ADD COLUMN category text NOT NULL DEFAULT '',
    ADD COLUMN brand text NOT NULL DEFAULT '', ADD COLUMN aliases text[] NOT NULL DEFAULT '{}',
    ADD COLUMN names jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(names)='object'),
    ADD COLUMN image_path text;
ALTER TABLE sku ADD COLUMN variant text NOT NULL DEFAULT '';
ALTER TABLE offer ADD COLUMN mrp_paise bigint CHECK (mrp_paise >= 0);

-- The shopping client explicitly selects one service site, not a global "current cart".
ALTER TABLE cart ADD COLUMN site_id uuid REFERENCES site;
UPDATE cart c SET site_id=q.site_id FROM (
    SELECT DISTINCT cart_id, site_id FROM quote
    WHERE cart_id IN (SELECT cart_id FROM quote GROUP BY cart_id HAVING count(DISTINCT site_id)=1)
) q WHERE c.id=q.cart_id;
-- Legacy fixture carts without an unambiguous site retain their M1 checkout path.
ALTER TABLE cart_item ADD COLUMN seen_unit_paise bigint CHECK (seen_unit_paise > 0),
    ADD COLUMN seen_eligible boolean;
