"""Own-stock COD only. A purchase row is the serialization point for the packing cutoff."""
import hashlib
import json

from django.db import IntegrityError, connection, transaction
from psycopg.types.json import Jsonb

from .checkout import Denied, first, rows
from .shopping import customer

CHECKS = {"shelfChecked", "quantityChecked", "batchExpiryChecked", "conditionChecked", "labelApplied"}

ORDER_VIEW = """
    SELECT p.id,p.state,p.fulfilment_version,q.site_id,q.zone_id,
           k.packer_id,k.phase,k.hold_reason
    FROM purchase p JOIN quote q ON q.id=p.quote_id
    JOIN tender t ON t.order_id=p.id AND t.method='cod'
    JOIN site h ON h.id=q.site_id JOIN seller s ON s.id=h.seller_id AND s.own_stock
    LEFT JOIN packing k ON k.order_id=p.id
    WHERE true
"""
GODOWN_SELLERS = "NOT EXISTS (SELECT 1 FROM seller_group g WHERE g.order_id=p.id AND g.seller_id<>s.id)"
DIRECT_RECEIPT = """EXISTS (SELECT FROM command_result receipt WHERE receipt.order_id=p.id
                            AND receipt.operation='submit' AND receipt.response->>'route'='shop_direct')"""


def grants(cur, actor, role):
    return rows(cur, "SELECT * FROM m2_live_grants(%s,%s)", (actor, role))


def visibility(cur, actor, role):
    if role == "customer":
        owner = customer(cur, actor)
        return " AND p.customer_id=%s", [owner["id"]]
    access = grants(cur, actor, role)
    if not access:
        raise Denied(403, "staff_role_required")
    sites = [g["site_id"] for g in access if g["site_id"]]
    zones = [g["zone_id"] for g in access if not g["site_id"]]
    condition = " AND (q.site_id=ANY(%s::uuid[]) OR q.zone_id=ANY(%s::uuid[]))"
    params = [sites, zones]
    if role == "packer":
        condition += " AND k.packer_id=%s AND p.state<>'cancelled'"
        params.append(actor)
    return condition, params


def summary(order):
    return {"orderId": order["id"], "state": order["state"], "version": order["fulfilment_version"],
            "packing": order["phase"] or "unassigned"}


@transaction.atomic
def queue(actor, role, after):
    with connection.cursor() as cur:
        scope, params = visibility(cur, actor, role)
        data = rows(cur, ORDER_VIEW + " AND " + GODOWN_SELLERS + scope + """
            AND p.state IN ('received','confirmed') AND (%s::uuid IS NULL OR p.id>%s)
            ORDER BY p.id LIMIT 51""", (*params, after, after))
        return {"orders": [summary(o) for o in data[:50]], "next": data[49]["id"] if len(data)>50 else None}


def scoped_order(cur, actor, role, order_id, *, for_write):
    scope, params = visibility(cur, actor, role)
    # Customer cancellation covers both routes. Staff packing remains godown-only.
    route = f"({GODOWN_SELLERS} OR {DIRECT_RECEIPT})" if role == "customer" else GODOWN_SELLERS
    query = ORDER_VIEW + " AND " + route + scope + " AND p.id=%s"
    params.append(order_id)
    # A concurrent reassignment may have committed while this query waited.
    # Re-read the joined assignment after the purchase lock is ours.
    lock_clause = " FOR UPDATE OF p" if for_write else " FOR SHARE OF p"
    if not first(cur, query + lock_clause, params):
        raise Denied(404, "not_found")
    order = first(cur, query, params)
    if not order:
        raise Denied(404, "not_found")
    return order


@transaction.atomic
def detail(actor, role, order_id):
    with connection.cursor() as cur:
        order = scoped_order(cur, actor, role, order_id, for_write=False)
        lines = rows(cur, """
            SELECT r.id AS "reservationId",l.product_label AS name,l.pack_label AS pack,
                   r.qty AS quantity,r.lot_id AS "batchRef",b.expiry,r.disposition,
                   r.bin_ref AS "binRef" FROM order_line l JOIN reservation r ON r.line_id=l.id
            JOIN lot b ON b.id=r.lot_id WHERE l.order_id=%s ORDER BY l.id,r.id""", (order_id,))
        result = {**summary(order), "items":lines}
        if role=="manager":
            result.update(siteId=order["site_id"], packerId=order["packer_id"])
        if order["phase"]=="hold":
            result.update(holdReason=order["hold_reason"], contactRoute="manager_connected_call")
        return result


def assign(cur, order, target):
    if order["state"] not in ("received","confirmed"):
        raise Denied(409, "packing_closed")
    if not any(g["site_id"] == order["site_id"] for g in grants(cur, target, "packer")):
        raise Denied(404, "packer_not_available")
    if str(order["packer_id"]) == target:
        raise Denied(409, "already_assigned")
    # Reassignment transfers responsibility, never clears a bin or an exception.
    cur.execute("""INSERT INTO packing(order_id,packer_id,phase) VALUES (%s,%s,'assigned')
                   ON CONFLICT(order_id) DO UPDATE SET packer_id=excluded.packer_id""", (order["id"],target))
    return "confirmed", "reassignment" if order["packer_id"] else "initial_assignment"


def mark_reservation(cur, order, operation, data):
    if order["phase"] not in ("assigned","picking"):
        raise Denied(409, "packing_not_active")
    held = first(cur, """SELECT r.id,r.disposition FROM reservation r JOIN order_line l ON l.id=r.line_id
                         WHERE r.id=%s AND l.order_id=%s""", (data["reservationId"],order["id"]))
    if not held:
        raise Denied(404, "not_found")
    if operation=="pick":
        if held["disposition"]!="held":
            raise Denied(409, "pick_already_recorded")
        cur.execute("UPDATE reservation SET disposition='picked',bin_ref=%s WHERE id=%s",
                    (data["binRef"],held["id"]))
        cur.execute("UPDATE packing SET phase='picking' WHERE order_id=%s", (order["id"],))
        return "confirmed","bin_pick"
    cur.execute("UPDATE reservation SET disposition='awaiting_inspection' WHERE id=%s", (held["id"],))
    cur.execute("UPDATE packing SET phase='hold',hold_reason=%s WHERE order_id=%s", (data["reason"],order["id"]))
    return "confirmed",data["reason"]


def finish(cur, actor, order, data, now):
    if order["phase"]!="picking" or not all(data[k] is True for k in CHECKS):
        raise Denied(409, "packing_not_ready")
    try:
        cur.execute("SELECT m2_settle_holds(%s,true,%s,%s)", (order["id"],actor,now))
    except IntegrityError as exc:
        if exc.__cause__.diag.constraint_name == "packing_not_ready":
            raise Denied(409,"packing_not_ready") from None
        raise
    cur.execute("""UPDATE packing SET phase='complete',checked_at=%s,checked_by=%s,checklist=%s
                   WHERE order_id=%s AND phase='picking'""", (now,actor,Jsonb({k:data[k] for k in CHECKS}),order["id"]))
    if not cur.rowcount:
        return "confirmed", "expiry_hold"
    return "packed","packing_complete"


def cancel(cur, actor, order, now):
    if order["state"] not in ("received","confirmed"):
        raise Denied(409,"packing_complete" if order["state"]=="packed" else "order_closed")
    cur.execute("UPDATE slot SET booked=booked-1 FROM purchase p WHERE p.id=%s AND slot.id=p.slot_id",
                (order["id"],))
    cur.execute("SELECT m2_settle_holds(%s,false,%s,%s)", (order["id"],actor,now))
    cur.execute("UPDATE tender SET state='cancelled' WHERE order_id=%s", (order["id"],))
    cur.execute("UPDATE packing SET phase='cancelled' WHERE order_id=%s", (order["id"],))
    return "cancelled","customer_cancellation"


@transaction.atomic
def command(actor, role, order_id, operation, key, data, clock):
    digest = hashlib.sha256(json.dumps([str(order_id),data],sort_keys=True).encode()).hexdigest()
    with connection.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",(f"{actor}:packing:{operation}:{key}",))
        order = scoped_order(cur, actor, role, order_id, for_write=True)
        previous = first(cur, """SELECT digest,version,order_state,reason FROM packing_event
                                 WHERE actor_id=%s AND operation=%s AND command_key=%s""",(actor,operation,key))
        if previous:
            if digest != previous["digest"]:
                raise Denied(409,"key_conflict")
            return acknowledgement(order_id,previous["order_state"],previous["version"],previous["reason"])
        if operation=="cancel" and order["state"]=="packed":
            raise Denied(409,"packing_complete")
        if data.get("expectedVersion",order["fulfilment_version"]) != order["fulfilment_version"]:
            raise Denied(409,"stale_version")
        now = clock()
        if operation=="assign":
            state, reason = assign(cur, order, data["packerId"])
        elif operation in ("pick","hold"):
            state, reason = mark_reservation(cur, order, operation, data)
        elif operation=="complete":
            state, reason = finish(cur, actor, order, data, now)
        elif operation=="cancel":
            state, reason = cancel(cur, actor, order, now)
        else:
            raise ValueError("unknown operation")
        version = order["fulfilment_version"] + 1
        reservation_id = data.get("reservationId")
        if reason == "expiry_hold":
            affected = rows(cur, """SELECT reservation_id FROM packing_expiry_item
                                    WHERE order_id=%s AND version=%s LIMIT 2""", (order_id,version))
            if len(affected) == 1:
                reservation_id = affected[0]["reservation_id"]
        cur.execute("UPDATE purchase SET state=%s,fulfilment_version=%s WHERE id=%s",(state,version,order_id))
        cur.execute("""INSERT INTO packing_event(actor_id,operation,command_key,digest,order_id,happened_at,reason,
                       previous_packer,assigned_packer,reservation_id,version,order_state)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (actor,operation,key,digest,order_id,now,reason,order["packer_id"],
                     data.get("packerId",order["packer_id"]),reservation_id,version,state))
        return acknowledgement(order_id,state,version,reason)


def acknowledgement(order_id, state, version, reason):
    result = {"orderId":order_id,"state":state,"version":version}
    if reason == "expiry_hold":
        result["error"] = "packing_hold"
    return result
