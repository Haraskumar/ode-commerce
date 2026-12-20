"""Seller-controlled indicative stock. No cart, claim, custody or money writes."""
from uuid import UUID

from django.db import connection, transaction

from .checkout import Denied, first, rows


def grants(cur, actor):
    scope = rows(cur, "SELECT * FROM m4_vendor_scope(%s)", (actor,))
    if not scope:
        raise Denied(403, "vendor_required")
    return [row["seller_id"] for row in scope]


PROJECTION = """
    SELECT o.id AS "offerId", s.id AS "sellerId", s.label AS seller,
           CASE WHEN nullif(btrim(k.variant),'') IS NULL THEN p.label
                ELSE p.label || ' (' || btrim(k.variant) || ')' END AS name,
           k.pack, o.unit_paise AS "unitPaise",
           e.quantity AS "indicativeQuantity", coalesce(e.version,0) AS version
    FROM offer o JOIN seller s ON s.id=o.seller_id
    JOIN sku k ON k.id=o.sku_id JOIN product p ON p.id=k.product_id
    LEFT JOIN LATERAL (
        SELECT quantity,version FROM vendor_availability_event
        WHERE offer_id=o.id ORDER BY version DESC LIMIT 1
    ) e ON true
    WHERE o.listed AND NOT s.own_stock AND o.seller_id=ANY(%s)
"""


@transaction.atomic
def offers(actor: UUID, after, limit: int):
    with connection.cursor() as cur:
        sellers = grants(cur, actor)
        page = rows(cur, PROJECTION + """
            AND (%s::uuid IS NULL OR o.id>%s) ORDER BY o.id LIMIT %s
        """, (sellers, after, after, limit + 1))
        return {"offers": page[:limit], "next": page[limit - 1]["offerId"] if len(page) > limit else None}


def locked_offer(cur, offer, actor):
    row = first(cur, "SELECT * FROM m4_lock_vendor_offer(%s,%s)", (offer, actor))
    if not row:
        grants(cur, actor)  # Distinguish no vendor authority from an inaccessible offer.
        raise Denied(404, "not_found")
    return row


@transaction.atomic
def report(actor: UUID, offer: str, expected: int, quantity: int, key: str, clock):
    with connection.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                    (f"{actor}:vendor-availability:{key}",))
        target = locked_offer(cur, offer, actor)
        prior = first(cur, """SELECT offer_id, version, quantity FROM vendor_availability_event
                              WHERE actor_id=%s AND command_key=%s""", (actor, key))
        version = expected + 1
        if prior:
            if (prior["offer_id"], prior["version"], prior["quantity"]) != (target["id"], version, quantity):
                raise Denied(409, "key_conflict")
        else:
            current = first(cur, """SELECT coalesce(max(version),0) AS version
                                    FROM vendor_availability_event WHERE offer_id=%s""", (offer,))
            if current["version"] != expected:
                raise Denied(409, "refresh_availability")
            seller = target["seller_id"]
            cur.execute("""INSERT INTO vendor_availability_event
                (offer_id,seller_id,version,quantity,grant_id,actor_id,command_key,reported_at)
                VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                        (offer, seller, version, quantity, target["grant_id"], actor, key, clock()))
        return {"offerId": offer, "version": version, "indicativeQuantity": quantity}
