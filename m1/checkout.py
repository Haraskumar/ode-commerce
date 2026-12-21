"""Synthetic immediate-COD command. All authoritative decisions share one transaction."""
from collections import defaultdict
from datetime import timedelta
from hashlib import sha256
import json
from uuid import UUID, uuid4
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import connection, transaction
from psycopg.types.json import Jsonb

IST = ZoneInfo("Asia/Kolkata")
POLICY = "ordinary-immediate-m1"
MIN_TRAVEL = timedelta(minutes=10)  # Synthetic immediate-route model.


class Denied(Exception):
    def __init__(self, status, code, **detail):
        self.status = status
        self.body = {"error": code, **detail}


def rows(cursor, sql, params=()):
    cursor.execute(sql, params)
    columns = [column[0] for column in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def first(cursor, sql, params=()):
    return next(iter(rows(cursor, sql, params)), None)


def immediate_fee(eligible):
    for threshold, fee in ((9900, 2000), (20000, 1000), (25000, 500)):
        if eligible < threshold:
            return fee
    return 0


def make_terms(items, version, slot):
    lines = [{"offer": str(x["offer"]), "seller": str(x["seller"]), "issuer": x["issuer"],
              "pack": x["pack"], "label": x["label"], "qty": x["qty"], "price": x["price"],
              "eligible": x["eligible"]} for x in items]
    goods = sum(x["qty"] * x["price"] for x in lines)
    fee = immediate_fee(sum(x["qty"] * x["price"] for x in lines if x["eligible"]))
    if goods + fee > 2**63 - 1:
        raise Denied(409, "refresh_cart")
    return {"lines": lines, "policy": version, "fee": fee, "total": goods + fee,
            "window": [slot[field].astimezone(IST).isoformat() for field in ("starts_at", "ends_at")]}


def live_items(cursor, cart):
    return rows(cursor, "SELECT * FROM m1_checkout_items(%s) ORDER BY offer", (cart,))


def locked_slot(cursor, slot_id, site_id, locality):
    slot = first(cursor, "SELECT * FROM m1_checkout_slot(%s,%s)", (slot_id, site_id))
    if (not slot or not slot["active"] or slot["closed"] or slot["booked"] >= slot["capacity"]
            or slot["locality"] != locality):
        raise Denied(409, "refresh_slot")
    return slot


def feasible_delivery(slot, eta, now):
    start = slot["starts_at"].astimezone(IST)
    end = slot["ends_at"].astimezone(IST)
    return (start.date() == end.date() and start.hour >= 6
            and end <= end.replace(hour=22, minute=0, second=0, microsecond=0)
            and max(start, now + MIN_TRAVEL) <= eta <= end)


def allowed_items(items, slot):
    return bool(items) and all(i["listed"] and i["own_stock"] and i["seller"] == slot["seller_id"]
                               for i in items)


def plan_holds(cursor, items, site, delivery_date):
    candidates = rows(cursor, """
        SELECT id, offer_id, expiry, cleared-held AS available FROM lot
        WHERE site_id=%s AND offer_id=ANY(%s) AND (expiry IS NULL OR expiry >= %s)
        ORDER BY id FOR UPDATE
    """, (site, [x["offer"] for x in items], delivery_date))
    lots = defaultdict(list)
    for lot in candidates:
        lots[lot["offer_id"]].append(lot)
    result = {}
    for item in items:
        remaining = item["qty"]
        holds = []
        # Lock by ID, then choose first expiry; undated legitimate lots sort last.
        for lot in sorted(lots[item["offer"]], key=lambda l: (l["expiry"] is None, l["expiry"], l["id"])):
            if lot["expiry"] is None and item["requires_expiry"]:
                continue
            take = min(remaining, lot["available"])
            if take:
                holds.append((lot["id"], take))
                remaining -= take
            if not remaining:
                break
        if remaining:
            raise Denied(409, "refresh_stock")
        result[item["offer"]] = holds
    return result


def write_order(cursor, q, terms, items, holds):
    rev = uuid4()
    order = first(cursor, """
        INSERT INTO purchase(quote_id,customer_id,slot_id,effective_revision_id,state)
        VALUES (%s,%s,%s,%s,'received') RETURNING id
    """, (q["id"], q["customer_id"], q["slot_id"], rev))["id"]
    cursor.execute("INSERT INTO revision(id,order_id,seq,total_paise) VALUES (%s,%s,1,%s)",
                   (rev, order, terms["total"]))
    group = first(cursor, """
        INSERT INTO seller_group(order_id,seller_id,issuer_label) VALUES (%s,%s,%s) RETURNING id
    """, (order, items[0]["seller"], items[0]["issuer"]))["id"]
    for item in items:
        line = first(cursor, """
            INSERT INTO order_line(group_id,order_id,offer_id,seller_id,product_label,pack_label)
            VALUES (%s,%s,%s,%s,%s,%s) RETURNING id
        """, (group, order, item["offer"], item["seller"], item["label"], item["pack"]))["id"]
        cursor.execute("""
            INSERT INTO charge(order_id,revision_id,line_id,kind,qty,unit_paise,net_paise,eligible)
            VALUES (%s,%s,%s,'goods',%s,%s,%s,%s)
        """, (order, rev, line, item["qty"], item["price"], item["qty"] * item["price"], item["eligible"]))
        for lot, qty in holds[item["offer"]]:
            cursor.execute("UPDATE lot SET held=held+%s WHERE id=%s AND cleared-held >= %s", (qty, lot, qty))
            if cursor.rowcount != 1:
                raise Denied(409, "refresh_stock")
            cursor.execute("INSERT INTO reservation(line_id,lot_id,offer_id,qty) VALUES (%s,%s,%s,%s)",
                           (line, lot, item["offer"], qty))
    cursor.execute("""
        INSERT INTO charge(order_id,revision_id,kind,qty,unit_paise,net_paise,eligible)
        VALUES (%s,%s,'fee',1,%s,%s,false)
    """, (order, rev, terms["fee"], terms["fee"]))
    tender = first(cursor, """
        INSERT INTO tender(order_id,method,state,expected_paise) VALUES (%s,'cod','due',%s) RETURNING id
    """, (order, terms["total"]))["id"]
    cursor.execute("""
        INSERT INTO allocation(charge_id,tender_id,order_id,amount_paise)
        SELECT id,%s,order_id,net_paise FROM charge WHERE order_id=%s AND net_paise>0
    """, (tender, order))
    cursor.execute("UPDATE cart SET consumed=true WHERE id=%s", (q["cart_id"],))
    cursor.execute("UPDATE slot SET booked=booked+1 WHERE id=%s", (q["slot_id"],))
    return {"orderId": str(order), "state": "received", "payment": "due", "feePaise": terms["fee"],
            "payablePaise": terms["total"], "currency": "INR", "deliveryEstimate": q["eta"].astimezone(IST).isoformat()}


@transaction.atomic
def submit(actor: UUID, key: str, payload: dict, clock):
    digest = sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    with connection.cursor() as cur:
        # The transaction-scoped key guard also covers an absent result; failed writes leave no claim.
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"{actor}:submit:{key}",))
        customer = first(cur, "SELECT * FROM m1_checkout_customer(%s)", (actor,))
        if customer is None:
            raise Denied(401, "unauthenticated")
        q = first(cur, """
            SELECT q.*, c.version, c.consumed FROM quote q JOIN cart c ON c.id=q.cart_id
            WHERE q.id=%s AND q.customer_id=%s AND c.customer_id=%s
              AND (c.site_id IS NULL OR c.site_id=q.site_id) FOR UPDATE OF c
        """, (payload["quoteId"], customer["id"], customer["id"]))
        if not q:
            raise Denied(404, "not_found")
        prior = first(cur, """
            SELECT r.input_digest,r.response FROM command_result r JOIN purchase p ON p.id=r.order_id
            WHERE actor_id=%s AND operation='submit' AND client_key=%s AND p.customer_id=%s
        """, (actor, key, customer["id"]))
        if prior:
            if prior["input_digest"] != digest:
                raise Denied(409, "key_conflict")
            return 200, json.loads(prior["response"])
        from .intake import require_open
        require_open(cur, q["site_id"])
        if settings.ODE_BROWSER_DEMO and not first(cur,"SELECT m5_has_destination(%s,%s) AS bound",
                                                   (actor,q["id"]))["bound"]:
            raise Denied(409,"address_required")
        if customer["suspended"] or customer["prepaid_only"]:
            raise Denied(403, "order_restricted")
        if q["consumed"]:
            winner = first(cur, """SELECT p.id FROM purchase p JOIN quote q ON q.id=p.quote_id
                                  WHERE q.cart_id=%s AND p.customer_id=%s""", (q["cart_id"], customer["id"]))
            raise Denied(409, "cart_consumed", orderId=str(winner["id"]))
        if payload["cartVersion"] != q["cart_version"] or q["version"] != q["cart_version"]:
            raise Denied(409, "refresh_quote")
        slot = locked_slot(cur, q["slot_id"], q["site_id"], q["locality"])
        items = live_items(cur, q["cart_id"])
        version = first(cur, "SELECT version FROM policy WHERE id=%s", (q["policy_id"],))["version"]
        from . import partner
        direct = partner.sourcing(cur, items, q["site_id"])
        terms = make_terms(items, version, slot) | (direct or {})
        if (not direct and not allowed_items(items, slot)) or version != POLICY or terms != json.loads(q["terms"]):
            raise Denied(409, "refresh_quote")
        end = slot["ends_at"].astimezone(IST)
        holds = {item["offer"]: [] for item in items} if direct else plan_holds(cur, items, q["site_id"], end.date())
        now = clock()
        if q["expires_at"] <= now:
            raise Denied(409, "refresh_quote")
        if not feasible_delivery(slot, q["eta"], now) or (direct and now + partner.lead(direct) > q["eta"]):
            raise Denied(409, "refresh_slot")
        active = first(cur, """
            SELECT count(*) AS n FROM purchase p JOIN tender t ON t.order_id=p.id
            WHERE p.customer_id=%s AND p.state NOT IN ('delivered','cancelled') AND t.method='cod'
        """, (customer["id"],))["n"]
        if active >= settings.M1_COD_CAP:
            raise Denied(409, "active_order_limit")
        response = write_order(cur, q, terms, items, holds)
        if direct:
            item = items[0]
            cur.execute("""INSERT INTO partner_request(order_id,offer_id,seller_id,site_id,respond_by)
                VALUES (%s,%s,%s,%s,%s)""", (response["orderId"],item["offer"],item["seller"],q["site_id"],
                                              now + timedelta(minutes=direct["responseMinutes"])))
            response.update(route=direct["route"], notice=direct["notice"], partnerState="pending",
                            prepEstimateMinutes=direct["prepEstimateMinutes"], sellerId=str(item["seller"]),
                            items=terms["lines"], delayNotices=partner.DELAY_NOTICES, version=1)
        cur.execute("""
            INSERT INTO command_result(actor_id,customer_id,operation,client_key,input_digest,order_id,response)
            VALUES (%s,%s,'submit',%s,%s,%s,%s)
        """, (actor, customer["id"], key, digest, response["orderId"], Jsonb(response)))
        return 201, response
