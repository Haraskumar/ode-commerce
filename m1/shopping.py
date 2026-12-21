"""Site-scoped immediate shopping. Browsing and cart edits never commit stock."""
import json
from datetime import timedelta

from django.db import IntegrityError, connection, transaction
from psycopg.types.json import Jsonb

from . import partner

from .checkout import (IST, MIN_TRAVEL, POLICY, Denied, allowed_items, feasible_delivery,
                       first, immediate_fee, live_items, locked_slot, make_terms, plan_holds, rows)

# Synthetic clock inputs only; not approved production expiry or ETA policies.
QUOTE_LIFETIME = timedelta(minutes=5)
DISPLAY_LEAD = timedelta(minutes=20)
MAX_QUANTITY = 2**31 - 1


def customer(cur, actor):
    record = first(cur, "SELECT * FROM m1_checkout_customer(%s)", (actor,))
    if not record:
        raise Denied(401, "unauthenticated")
    return record


def parse_area(locality: str) -> dict:
    """Keep stable zone.locality identifier distinct from display components (no schema expansion)."""
    parts = [p.strip() for p in locality.split(",") if p.strip()]
    if len(parts) >= 3:
        village, district, state = parts[0], parts[1], ", ".join(parts[2:])
        label = f"{village}, {district}"
    elif len(parts) == 2:
        village, district, state = parts[0], parts[1], ""
        label = f"{village}, {district}"
    else:
        village, district, state = locality, "", ""
        label = locality
    return {"id": locality, "locality": locality, "village": village,
            "district": district, "state": state, "label": label}


def site_area(site_id):
    with connection.cursor() as cur:
        row = first(cur, """SELECT t.id, t.zone_id, z.locality, z.active
            FROM site t JOIN zone z ON z.id=t.zone_id JOIN seller s ON s.id=t.seller_id
            WHERE t.id=%s AND s.own_stock""", (site_id,))
        if not row:
            raise Denied(404, "not_found")
        active = bool(row["active"])
        areas = [parse_area(row["locality"])] if active else []
        from .intake import state
        return {"siteId": row["id"], "zoneId": row["zone_id"], "active": active, "areas": areas,
                "intakePaused":state(cur,site_id)["paused"]}


def service_site(cur, site_id, *, owned_cart=False):
    site = first(cur, """
        SELECT t.id, t.zone_id, z.locality FROM site t JOIN zone z ON z.id=t.zone_id
        JOIN seller s ON s.id=t.seller_id
        WHERE t.id=%s AND z.active AND s.own_stock
    """, (site_id,))
    if not site:
        if owned_cart:
            raise Denied(409, "refresh_slot")
        raise Denied(404, "not_found")
    return site


def quote_eta(slot, now):
    return min(slot["ends_at"], max(slot["starts_at"], now + DISPLAY_LEAD))


def immediate_slot(cur, zone, now, minimum=MIN_TRAVEL):
    # Only in-hours immediate delivery today. Never silently offer a different service day.
    local = now.astimezone(IST)
    opening = local.replace(hour=6, minute=0, second=0, microsecond=0)
    closing = opening.replace(hour=22)
    if not opening <= now < closing:
        return None
    slot = first(cur, """
        SELECT id, starts_at, ends_at FROM slot
        WHERE zone_id=%s AND NOT closed AND booked<capacity AND starts_at>=%s
          AND ends_at<=%s AND ends_at>%s
        ORDER BY greatest(starts_at,%s), ends_at, id LIMIT 1
    """, (zone, opening, closing, now + minimum, now + DISPLAY_LEAD))
    if slot:
        slot["eta"] = quote_eta(slot, now)
    return slot


# Joining through site AND seller keeps private/unlisted/other-source offers out
# of all three public projections. No raw quantities, costs or lot IDs leave the service.
PRODUCTS = """
    FROM site t JOIN zone z ON z.id=t.zone_id AND z.active
    JOIN seller s ON s.id=t.seller_id AND s.own_stock
    JOIN offer o ON o.seller_id=s.id AND o.listed
    JOIN sku k ON k.id=o.sku_id JOIN product p ON p.id=k.product_id
    JOIN LATERAL (
        SELECT count(*) AS lots, COALESCE(sum(b.cleared-b.held) FILTER (
            WHERE b.expiry >= %s OR (b.expiry IS NULL AND NOT k.requires_expiry)),0) AS units
        FROM lot b WHERE b.site_id=t.id AND b.offer_id=o.id
    ) a ON a.lots>0
    WHERE t.id=%s
"""
DISPLAY = """
    SELECT o.id, COALESCE(nullif(p.names->>%s,''),p.label) AS label, p.category, p.brand,
           k.variant,k.pack,p.image_path,o.mrp_paise,o.unit_paise,o.eligible,s.label AS seller,s.id AS seller_id,a.units
"""


PARTNER_PRODUCTS = """
    FROM site t JOIN zone z ON z.id=t.zone_id AND z.active
    JOIN seller h ON h.id=t.seller_id AND h.own_stock
    JOIN partner_site ps ON ps.site_id=t.id AND ps.active
    JOIN seller s ON s.id=ps.seller_id AND NOT s.own_stock
    JOIN offer o ON o.seller_id=s.id AND o.listed
    JOIN sku k ON k.id=o.sku_id JOIN product p ON p.id=k.product_id
    JOIN partner_availability a ON a.offer_id=o.id
    WHERE t.id=%s
"""
PARTNER_DISPLAY = DISPLAY + ',ps.prep_minutes,ps.response_minutes '


def partner_item(cur, site, offer):
    return first(cur, PARTNER_DISPLAY + PARTNER_PRODUCTS + " AND o.id=%s", ("en", site, offer))


def public_item(row, lang="en"):
    return {"offerId": row["id"], "name": row["label"], "brand": row["brand"],
            "category": row["category"], "variant": row["variant"], "pack": row["pack"],
            "imagePath": row["image_path"], "mrpPaise": row["mrp_paise"],
            "unitPaise": row["unit_paise"], "feeEligible": row["eligible"],
            "seller": row["seller"], "available": row["units"] > 0,
            **({"route":"shop_direct", "sellerId":row["seller_id"], "availability":"provisional",
                "prepEstimateMinutes":row["prep_minutes"], "notice":partner.DELAY_NOTICES[lang],
                "delayNotices":partner.DELAY_NOTICES}
               if "prep_minutes" in row else {})}


def catalogue(site_id, now, *, lang, limit, after=None, query="", category="", offer=None, categories=False,
              partner_source=False):
    with connection.cursor() as cur:
        site = service_site(cur, site_id)
        slot = immediate_slot(cur, site["zone_id"], now)
        params = [now.astimezone(IST).date(), site_id]
        source, display = PRODUCTS, DISPLAY
        if partner_source:
            source, display, params = PARTNER_PRODUCTS, PARTNER_DISPLAY, [site_id]
        if categories:
            source += " AND a.units>0 AND p.category>%s GROUP BY p.category ORDER BY p.category LIMIT %s"
            page = rows(cur, "SELECT p.category " + source, (*params, after or "", limit + 1))
            names = [r["category"] for r in page[:limit]]
            return {"categories": names, "next": names[-1] if len(page) > limit else None}
        if offer:
            source += " AND o.id=%s"
            params.append(offer)
        else:
            source += " AND a.units>0"
            if after:
                source += " AND o.id>%s"
                params.append(after)
            if category:
                source += " AND p.category=%s"
                params.append(category)
            if query:
                source += """ AND EXISTS (SELECT 1 FROM unnest(p.aliases ||
                              ARRAY[p.label,p.brand,p.names->>'en',p.names->>'hi',p.names->>'gu']) AS term
                              WHERE strpos(lower(term),lower(%s))>0)"""
                params.append(query)
        page = rows(cur, display + source + " ORDER BY o.id LIMIT %s", (lang, *params, limit + 1))
        estimate = slot["eta"].astimezone(IST).isoformat() if slot else None
        if partner_source:
            # Different shops may have different response and prep estimates.
            estimate = None
            local = now.astimezone(IST)
            opening = local.replace(hour=6,minute=0,second=0,microsecond=0)
            closing = opening.replace(hour=22)
            windows = rows(cur,"""SELECT starts_at,ends_at FROM slot WHERE zone_id=%s AND NOT closed
                AND booked<capacity AND starts_at>=%s AND ends_at<=%s AND ends_at>%s
                ORDER BY greatest(starts_at,%s),ends_at,id""",(site["zone_id"],opening,closing,now,now+DISPLAY_LEAD)
            ) if opening<=now<closing else []
            for item in page:
                earliest = now + timedelta(minutes=item["prep_minutes"] + item["response_minutes"]) + MIN_TRAVEL
                window = next((s for s in windows if s["ends_at"]>earliest),None)
                item["partner_eta"] = max(window["starts_at"],earliest).astimezone(IST).isoformat() if window else None
        if offer:
            if not page:
                raise Denied(404, "not_found")
            return {**public_item(page[0], lang), "deliveryEstimate": page[0].get("partner_eta", estimate), "currency": "INR"}
        return {"items": [{**public_item(r, lang), **({"deliveryEstimate":r["partner_eta"]} if partner_source else {})}
                          for r in page[:limit]], "deliveryEstimate": estimate,
                "currency": "INR", "next": page[limit - 1]["id"] if len(page) > limit else None}


def owned_cart(cur, actor, cart_id):
    owner = customer(cur, actor)
    cart = first(cur, """SELECT id,site_id,version,consumed FROM cart WHERE id=%s
                         AND customer_id=%s FOR UPDATE""", (cart_id, owner["id"]))
    if not cart:
        raise Denied(404, "not_found")
    return owner, cart


def check_version(cart, version):
    if cart["consumed"]:
        raise Denied(409, "cart_consumed")
    if cart["version"] != version:
        raise Denied(409, "refresh_cart")
    if not cart["site_id"]:
        raise Denied(409, "select_service_area")


def cart_view(cur, cart, now):
    lines = rows(cur, """SELECT offer_id,qty,seen_unit_paise,seen_eligible FROM cart_item
                         WHERE cart_id=%s ORDER BY offer_id""", (cart["id"],))
    offers = {}
    if lines:
        available = rows(cur, DISPLAY + PRODUCTS + " AND o.id=ANY(%s)",
                         ("en", now.astimezone(IST).date(), cart["site_id"], [l["offer_id"] for l in lines]))
        offers = {r["id"]: r for r in available}
        missing = [l["offer_id"] for l in lines if l["offer_id"] not in offers]
        if missing:
            partners = rows(cur,PARTNER_DISPLAY + PARTNER_PRODUCTS + " AND o.id=ANY(%s)",("en",cart["site_id"],missing))
            offers.update((r["id"],r) for r in partners)
    output = []
    for line in lines:
        item = offers.get(line["offer_id"])
        warnings = []
        if not item or item["units"] < line["qty"]:
            warnings.append("unavailable_quantity")
        if item and line["seen_unit_paise"] is not None and (
                item["unit_paise"] != line["seen_unit_paise"] or item["eligible"] != line["seen_eligible"]):
            warnings.append("terms_changed")
        output.append({"offerId": line["offer_id"], "quantity": line["qty"], "warnings": warnings,
                       "current": public_item(item) if item else None})
    summary = {}
    if output and all(line["current"] and not line["warnings"] for line in output):
        amounts = [line["quantity"]*line["current"]["unitPaise"] for line in output]
        fee = immediate_fee(sum(amount for amount,line in zip(amounts,output) if line["current"]["feeEligible"]))
        needs_godown = len({item["seller_id"] for item in offers.values()})>1
        summary = {"goodsPaise":sum(amounts),"feePaise":fee,"payablePaise":sum(amounts)+fee,
                   "requiresConsolidation":needs_godown}
    return {"cartId": cart["id"], "siteId": cart["site_id"], "cartVersion": cart["version"],
            "consumed": cart["consumed"], "items": output, "currency": "INR","estimate":summary}


@transaction.atomic
def order_history(actor, limit: int, after: str | None) -> dict:
    """Use immutable quote ETA + order ID, not mutable fulfilment state or a guessed creation date."""
    with connection.cursor() as cur:
        owner = customer(cur, actor)["id"]
        cursor = None
        if after:
            cursor = first(cur, """SELECT q.eta FROM purchase p JOIN quote q ON q.id=p.quote_id
                                   WHERE p.customer_id=%s AND p.id=%s""", (owner, after))
            if not cursor:
                raise Denied(404, "not_found")
        page = rows(cur, """
            SELECT p.id AS "orderId", p.state, q.eta AS "originalDeliveryEstimate",
                   t.expected_paise AS "originalTotalPaise", g.issuer_label AS seller
            FROM purchase p JOIN quote q ON q.id=p.quote_id
            JOIN tender t ON t.order_id=p.id JOIN seller_group g ON g.order_id=p.id
            WHERE p.customer_id=%s AND (%s::uuid IS NULL OR (q.eta,p.id)<(%s,%s::uuid))
            ORDER BY q.eta DESC,p.id DESC LIMIT %s
        """, (owner, after, cursor["eta"] if cursor else None, after, limit + 1))
        return {"orders": page[:limit], "next": page[limit-1]["orderId"] if len(page) > limit else None}


@transaction.atomic
def list_carts(actor, limit, after):
    with connection.cursor() as cur:
        owner = customer(cur, actor)
        page = rows(cur, """SELECT id,site_id,version FROM cart WHERE customer_id=%s AND NOT consumed
                            AND (%s::uuid IS NULL OR id>%s) ORDER BY id LIMIT %s""",
                    (owner["id"], after, after, limit + 1))
        return {"carts": [{"cartId": c["id"], "siteId": c["site_id"], "cartVersion": c["version"]}
                          for c in page[:limit]], "next": page[limit-1]["id"] if len(page) > limit else None}


@transaction.atomic
def open_cart(actor, site_id, now):
    with connection.cursor() as cur:
        owner = customer(cur, actor)
        service_site(cur, site_id)
        cart = first(cur, """INSERT INTO cart(customer_id,site_id,version) VALUES (%s,%s,1)
                             RETURNING id,site_id,version,consumed""", (owner["id"], site_id))
        return cart_view(cur, cart, now)


@transaction.atomic
def get_cart(actor, cart_id, now):
    with connection.cursor() as cur:
        _, cart = owned_cart(cur, actor, cart_id)
        return cart_view(cur, cart, now)


@transaction.atomic
def edit_line(actor, cart_id, offer, version, action, quantity, now):
    with connection.cursor() as cur:
        _, cart = owned_cart(cur, actor, cart_id)
        check_version(cart, version)
        if action != "DELETE":
            service_site(cur, cart["site_id"], owned_cart=True)
        existing = first(cur, "SELECT qty FROM cart_item WHERE cart_id=%s AND offer_id=%s", (cart_id, offer))
        if action != "POST" and not existing:
            raise Denied(404, "not_found")
        if action == "DELETE":
            cur.execute("DELETE FROM cart_item WHERE cart_id=%s AND offer_id=%s", (cart_id, offer))
        else:
            item = first(cur, DISPLAY + PRODUCTS + " AND o.id=%s",
                         ("en", now.astimezone(IST).date(), cart["site_id"], offer))
            if not item:
                item = partner_item(cur, cart["site_id"], offer)
            if not item:
                raise Denied(404, "not_found")
            desired = quantity + (existing["qty"] if existing and action == "POST" else 0)
            if first(cur,"""SELECT 1 FROM cart_item i JOIN offer o ON o.id=i.offer_id
                JOIN offer incoming ON incoming.id=%s WHERE i.cart_id=%s AND o.seller_id<>incoming.seller_id LIMIT 1""",
                     (offer,cart_id)):
                raise Denied(409, "unsupported_partner_basket")
            if desired > MAX_QUANTITY or desired > item["units"]:
                raise Denied(409, "unavailable_quantity")
            try:
                with transaction.atomic():
                    cur.execute("""INSERT INTO cart_item(cart_id,offer_id,qty,seen_unit_paise,seen_eligible)
                                   VALUES (%s,%s,%s,%s,%s) ON CONFLICT(cart_id,offer_id) DO UPDATE SET
                                   qty=excluded.qty,seen_unit_paise=excluded.seen_unit_paise,
                                   seen_eligible=excluded.seen_eligible""",
                                (cart_id, offer, desired, item["unit_paise"], item["eligible"]))
            except IntegrityError as exc:
                cause = exc.__cause__
                if cause.sqlstate != "23514" or cause.diag.constraint_name != "cart_item_seller_scope":
                    raise
                raise Denied(409, "refresh_cart") from None
        cart["version"] = first(cur, "UPDATE cart SET version=version+1 WHERE id=%s RETURNING version",
                                (cart_id,))["version"]
        return cart_view(cur, cart, now)


def quoted_bill(q):
    terms = q["terms"]
    subtotal = terms["total"] - terms["fee"]
    return {"quoteId": q["id"], "cartId": q["cart_id"], "cartVersion": q["cart_version"],
            "delivery": "immediate", "method": "cod", "currency": "INR",
            "items": [{"offerId": l["offer"], "seller": l["issuer"], "name": l["label"], "pack": l["pack"],
                       **({"sellerId":l["seller"]} if "route" in terms else {}),
                       "quantity": l["qty"], "unitPaise": l["price"], "feeEligible": l["eligible"],
                       "linePaise": l["qty"] * l["price"]} for l in terms["lines"]],
            "goodsPaise": subtotal, "eligiblePaise": sum(l["qty"] * l["price"] for l in terms["lines"] if l["eligible"]),
            "discountPaise": 0, "walletPaise": 0, "feePaise": terms["fee"], "payablePaise": terms["total"],
            "deliveryWindow": terms["window"], "deliveryEstimate": q["eta"].astimezone(IST).isoformat(),
            "expiresAt": q["expires_at"].astimezone(IST).isoformat(),
            **({"route":terms["route"], "notice":terms["notice"], "prepEstimateMinutes":terms["prepEstimateMinutes"],
                "delayNotices":partner.DELAY_NOTICES} if "route" in terms else {})}


@transaction.atomic
def issue_quote(actor, cart_id, version, locality, clock, address_id=None, address_version=None):
    with connection.cursor() as cur:
        owner, cart = owned_cart(cur, actor, cart_id)
        if owner["suspended"] or owner["prepaid_only"]:
            raise Denied(403, "order_restricted")
        check_version(cart, version)
        site = service_site(cur, cart["site_id"], owned_cart=True)
        # Discover a candidate without taking offer locks ahead of the slot lock.
        shop = first(cur, """SELECT o.seller_id FROM cart_item i JOIN offer o ON o.id=i.offer_id
            JOIN seller s ON s.id=o.seller_id WHERE i.cart_id=%s AND NOT s.own_stock LIMIT 1""", (cart_id,))
        if shop:
            timing = first(cur, """SELECT response_minutes, prep_minutes FROM partner_site
                WHERE site_id=%s AND seller_id=%s AND active""", (site["id"],shop["seller_id"]))
            if not timing:
                raise Denied(409, "refresh_cart")
            minimum = MIN_TRAVEL + timedelta(minutes=timing["response_minutes"] + timing["prep_minutes"])
            candidate = immediate_slot(cur, site["zone_id"], clock(), minimum)
        else:
            candidate = immediate_slot(cur, site["zone_id"], clock())
        if not candidate or site["locality"] != locality:
            raise Denied(409, "refresh_slot")
        slot = locked_slot(cur, candidate["id"], site["id"], locality)
        items = live_items(cur, cart_id)
        direct = partner.sourcing(cur, items, site["id"])
        if not direct and not allowed_items(items, slot):
            raise Denied(409, "refresh_cart")
        if not direct:
            plan_holds(cur, items, site["id"], slot["ends_at"].astimezone(IST).date())  # check only
        now = clock()
        # Discovery is advisory. Recompute the promise from the locked window
        # and current time after waiting for slot, offer and inventory locks.
        minimum = partner.lead(direct) if direct else MIN_TRAVEL
        # Keep five minutes of quote validity where the window allows, never truncate prep/travel.
        eta = min(slot["ends_at"], max(slot["starts_at"], now + minimum + QUOTE_LIFETIME)) if direct else quote_eta(slot, now)
        expires = min(now + QUOTE_LIFETIME, eta - minimum)
        local = now.astimezone(IST)
        if (expires <= now or not 6 <= local.hour < 22
                or slot["starts_at"].astimezone(IST).date() != local.date()
                or not feasible_delivery(slot, eta, now)):
            raise Denied(409, "refresh_slot")
        terms = make_terms(items, POLICY, slot) | (direct or {})
        # The extra columns are absent only on the historical migration rehearsal path.
        dest_cols = ",destination_id,destination_version" if address_id else ""
        dest_values = ",%s,%s" if address_id else ""
        destination = (address_id,address_version) if address_id else ()
        try:
            record = first(cur, f"""INSERT INTO quote(customer_id,cart_id,cart_version,policy_id,slot_id,site_id,
                zone_id,terms,locality,expires_at,eta{dest_cols})
                SELECT %s,%s,%s,id,%s,%s,%s,%s,%s,%s,%s{dest_values} FROM policy WHERE version=%s
                RETURNING id,cart_id,cart_version,expires_at,eta""",
                (owner["id"],cart_id,version,candidate["id"],site["id"],site["zone_id"],Jsonb(terms),locality,
                 expires,eta,*destination,POLICY))
        except IntegrityError as exc:
            if exc.__cause__.diag.constraint_name == "quote_destination_match":
                raise Denied(409,"refresh_address") from None
            raise
        if not record:
            raise Denied(409,"refresh_quote")
        return quoted_bill({**record, "terms": terms})


@transaction.atomic
def get_quote(actor, quote_id):
    with connection.cursor() as cur:
        owner = customer(cur, actor)
        q = first(cur, """SELECT id,cart_id,cart_version,eta,expires_at,terms FROM quote
                          WHERE id=%s AND customer_id=%s""", (quote_id, owner["id"]))
        if not q:
            raise Denied(404, "not_found")
        return quoted_bill({**q, "terms": json.loads(q["terms"])})
