"""Shop packing and physical release on the single accepted direct route."""
from django.db import connection, transaction
from psycopg.types.json import Jsonb

from . import partner
from .checkout import Denied, first


def supply(cur, actor, order, items):
    request = partner.scoped_request(cur, actor, order)
    if partner.shortage(cur,order):
        raise Denied(409,"stock_shortage")
    if partner.manifest(partner.goods(cur,[order])[order]) != items:
        raise Denied(409,"item_mismatch")
    stock = partner.lock_supply(cur, order, actor)
    if not stock["listed"] or not first(cur,"SELECT * FROM m4_service_terms(%s,%s)",
                                        (request["site_id"],request["seller_id"])):
        raise Denied(409,"shop_ineligible")
    return request


@transaction.atomic
def ready(actor, order, expected, items, key, clock):
    with connection.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",(f"{actor}:shop-ready:{key}",))
        request = supply(cur, actor, order, items)
        prior = first(cur,"SELECT order_id,version FROM shop_ready WHERE actor_id=%s AND command_key=%s",(actor,key))
        if prior:
            if str(prior["order_id"]) != order or prior["version"] != expected+1:
                raise Denied(409,"key_conflict")
        else:
            if (request["outcome"] != "accepted" or request["state"] != "confirmed"
                    or request["fulfilment_version"] != expected):
                raise Denied(409,"packing_not_ready")
            # Zero free units is normal: the last unit is already claimed by this order.
            if first(cur,"""SELECT 1 FROM order_line l LEFT JOIN partner_free_stock s USING(offer_id)
                WHERE order_id=%s AND coalesce(s.units,-1)<0 LIMIT 1""",(order,)):
                raise Denied(409,"packing_not_ready")
            multi = len(items)>1 or items[0]["quantity"]!=1
            cols,values = (",manifest",",%s") if multi else ("","")
            cur.execute(f"""INSERT INTO shop_ready(order_id,actor_id,command_key,offer_id,quantity,version,packed_at{cols})
                VALUES (%s,%s,%s,%s,%s,%s,%s{values})""",(order,actor,key,request["offer_id"],items[0]["quantity"],
                       expected+1,clock(),*((Jsonb(items),) if multi else ())))
            cur.execute("UPDATE purchase SET state='packed',fulfilment_version=%s WHERE id=%s",(expected+1,order))
        return {"orderId":order,"version":expected+1,"state":"packed","partnerState":"ready"}


def assignment(cur, order):
    return first(cur,"""SELECT t.rider_id,t.phase,t.holder_id,a.version AS assignment_version
        FROM delivery_task t JOIN m4_current_assignment a ON a.order_id=t.order_id
        WHERE t.shop_order_id=%s AND t.rider_id=a.assigned_rider""",(order,))


@transaction.atomic
def collection(actor, order):
    with connection.cursor() as cur:
        request = partner.scoped_request(cur,actor,order)
        task = assignment(cur,order)
        if partner.shortage(cur,order) or not task or request["state"]!="packed" or task["phase"]!="assigned" or task["holder_id"]:
            raise Denied(409,"no_shop_collection")
        items = partner.manifest(partner.goods(cur,[order])[order])
        handed = first(cur,"SELECT 1 FROM shop_release WHERE order_id=%s AND assignment_version=%s",
                       (order,task["assignment_version"]))
        return {"orderId":order,**partner.project_items(items),
                "riderId":task["rider_id"],"version":request["fulfilment_version"],"handedOver":bool(handed)}


@transaction.atomic
def release(actor, order, expected, items, rider, key, clock):
    with connection.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",(f"{actor}:shop-release:{key}",))
        request = supply(cur,actor,order,items)
        task = assignment(cur,order)
        if not task or str(task["rider_id"])!=rider:
            raise Denied(409,"assignment_changed")
        if not first(cur,"SELECT 1 AS active FROM m2_live_grants(%s,'rider') WHERE site_id=%s",(rider,request["site_id"])):
            raise Denied(409,"rider_unavailable")
        prior = first(cur,"""SELECT order_id,assignment_version,version FROM shop_release
            WHERE actor_id=%s AND command_key=%s""",(actor,key))
        if prior:
            if (str(prior["order_id"])!=order or prior["version"]!=expected+1
                    or prior["assignment_version"]!=task["assignment_version"]):
                raise Denied(409,"key_conflict")
        else:
            if (request["state"]!="packed" or task["phase"]!="assigned" or task["holder_id"]
                    or request["fulfilment_version"]!=expected):
                raise Denied(409,"shop_collection_closed")
            multi = len(items)>1 or items[0]["quantity"]!=1
            cols,values = (",manifest",",%s") if multi else ("","")
            cur.execute(f"""INSERT INTO shop_release(order_id,assignment_version,rider_id,actor_id,command_key,
                offer_id,version,handed_at{cols}) VALUES (%s,%s,%s,%s,%s,%s,%s,%s{values})
                ON CONFLICT(order_id,assignment_version) DO NOTHING""",
                (order,task["assignment_version"],rider,actor,key,request["offer_id"],expected+1,clock(),
                 *((Jsonb(items),) if multi else ())))
            if not cur.rowcount:
                raise Denied(409,"already_handed_over")
            cur.execute("UPDATE purchase SET fulfilment_version=%s WHERE id=%s",(expected+1,order))
        return {"orderId":order,"version":expected+1,"result":"shop_handover_reported"}
