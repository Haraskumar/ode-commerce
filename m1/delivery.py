"""Local final-mile COD. Task assignment, package custody, proof and cash are separate facts."""
import hmac
import json
from datetime import timedelta
from uuid import uuid4

from django.conf import settings
from django.db import connection, transaction
from psycopg.types.json import Jsonb

from .checkout import Denied, first, rows
from .identity import keyed, require_local
from . import partner
from .packing import grants, visibility

VIEW = """
    SELECT p.id,p.state,p.fulfilment_version,q.site_id,q.zone_id,q.locality,
           d.rider_id,d.holder_id,d.phase,d.delivered_at,t.expected_paise,
           origin.shop_id,origin.pickup_label,origin.offer_id,origin.product_label,origin.pack_label
    FROM purchase p JOIN quote q ON q.id=p.quote_id JOIN m4_dispatch_origin origin ON origin.order_id=p.id
    JOIN tender t ON t.order_id=p.id LEFT JOIN delivery_task d ON d.order_id=p.id
    WHERE t.method='cod' AND p.state IN ('packed','dispatched','delivered')
"""


def scoped(cur, actor, role, order_id, *, write, completed=False, proof=False):
    scope, params = visibility(cur, actor, role)
    if role == "rider":
        scope += " AND d.rider_id=%s"
        params.append(actor)
        if not completed:
            scope += " AND d.phase<>'delivered'"
    query = VIEW + scope + " AND p.id=%s"
    params.append(order_id)
    lock = " FOR UPDATE OF p" if write else " FOR SHARE OF p"
    if not first(cur, query + lock, params):
        raise Denied(404,"not_found")
    order = first(cur, query, params)  # fresh assignment after a possible lock wait
    if not order or (order.get("shop_id") and partner.shortage(cur,order_id)):
        raise Denied(404,"not_found")
    if proof and order["phase"]:
        order.update(first(cur, """SELECT proof_id,proof_nonce,proof_expires,window_start,wrong_attempts,issues
                                   FROM delivery_task WHERE order_id=%s""",(order_id,)))
    return order


def summary(o):
    return {"orderId":o["id"], "version":o["fulfilment_version"], "state":o["state"],
            "task":o["phase"] or "unassigned"}


@transaction.atomic
def queue(actor, role, after, history=False):
    with connection.cursor() as cur:
        scope, params = visibility(cur, actor, role)
        if role == "rider":
            scope += " AND d.rider_id=%s"
            params.append(actor)
        scope += " AND p.state='delivered'" if history else " AND p.state<>'delivered'"
        scope += " AND NOT EXISTS (SELECT FROM shortage_hold WHERE order_id=p.id)"
        page = rows(cur, VIEW + scope + " AND (%s::uuid IS NULL OR p.id>%s) ORDER BY p.id LIMIT 51",
                    (*params,after,after))
        return {"orders":[summary(o) for o in page[:50]], "next":page[49]["id"] if len(page)>50 else None}


@transaction.atomic
def direct_followup(actor, after, clock):
    """Evidence for the duty manager, not authority to change custody or cash."""
    with connection.cursor() as cur:
        scope, params = visibility(cur, actor, "manager")
        now = clock()
        page = rows(cur, """SELECT p.id AS "orderId", q.site_id AS "siteId",
                   p.fulfilment_version AS version, t.rider_id AS "assignedRiderId",
                   t.holder_id AS "recordedHolderId",
                   CASE WHEN t.phase='failed' THEN 'failed_delivery'
                        WHEN t.holder_id IS NOT NULL THEN 'estimate_passed'
                        ELSE 'awaiting_pickup_receipt' END AS kind,
                   CASE WHEN t.phase='failed' THEN failure.happened_at
                        WHEN t.holder_id IS NOT NULL THEN decision.delivery_eta ELSE h.handed_at END AS since,
                   CASE WHEN t.phase='failed' THEN failure.reason END AS reason, review.reviewed_at
            FROM delivery_task t JOIN purchase p ON p.id=t.shop_order_id JOIN quote q ON q.id=p.quote_id
            LEFT JOIN partner_decision decision ON decision.order_id=p.id
            LEFT JOIN m4_current_assignment a ON a.order_id=p.id AND a.assigned_rider=t.rider_id
            LEFT JOIN shop_release h ON h.order_id=p.id AND h.assignment_version=a.version AND h.rider_id=t.rider_id
            LEFT JOIN LATERAL (
                SELECT e.version,e.happened_at,e.reason FROM delivery_event e WHERE e.order_id=p.id AND (
                    e.operation='fail' OR (e.operation='deliver' AND e.http_status=409 AND e.reason<>'payment_due'))
                ORDER BY e.version DESC LIMIT 1
            ) failure ON t.phase='failed'
            LEFT JOIN followup_review review ON review.order_id=p.id AND review.report_version=failure.version
            WHERE ((p.state='packed' AND t.phase='assigned' AND t.holder_id IS NULL AND h.order_id IS NOT NULL)
                OR (p.state='dispatched' AND (t.phase='failed' OR
                    (t.holder_id IS NOT NULL AND decision.delivery_eta<=%s))))""" + scope +
            " AND (%s::uuid IS NULL OR p.id>%s) ORDER BY p.id LIMIT 51", (now, *params, after, after))
        for case in page[:50]:
            reviewed = case.pop("reviewed_at")
            if case["kind"]=="failed_delivery":
                case["reviewedAt"] = reviewed
            case["elapsedSeconds"] = max(0, int((now-case["since"]).total_seconds())) if case["since"] else None
        return {"cases":page[:50], "next":page[49]["orderId"] if len(page)>50 else None}


def outstanding(cur, o):
    collected = first(cur, "SELECT coalesce(sum(amount_paise),0) AS n FROM cod_collection WHERE order_id=%s",
                      (o["id"],))["n"]
    return o["expected_paise"] - int(collected)


@transaction.atomic
def detail(actor, role, order_id):
    with connection.cursor() as cur:
        o = scoped(cur,actor,role,order_id,write=False,completed=role=="manager")
        result = summary(o)
        if role=="manager":
            result.update(siteId=o["site_id"],assignedRider=o["rider_id"],packageHolder=o["holder_id"],
                          outstandingPaise=outstanding(cur,o))
        elif o["phase"]=="assigned":
            if o.get("shop_id") and o["holder_id"] is None:
                lines = partner.goods(cur,[order_id])[str(order_id)]
                for line in lines:
                    del line["unitPaise"]
                result.update(pickupSellerId=o["shop_id"],pickupShop=o["pickup_label"],**partner.project_items(lines))
            else:
                result.update(fromRiderId=o["holder_id"])
                if not o.get("shop_id"):
                    result["pickupSite"] = o["site_id"]
        elif o["phase"]=="in_transit":
            from .addresses import unpack
            snapshot = first(cur,"SELECT * FROM m6_rider_destination(%s,%s)",(order_id,actor))
            stop = unpack(snapshot) if snapshot else first(cur,"SELECT * FROM m3_delivery_stop(%s,%s)",(order_id,actor))
            result.update(locality=o["locality"],outstandingPaise=outstanding(cur,o))
            if stop:
                result.update(stop)
        elif o["phase"]=="failed" and o["holder_id"]==actor:
            result["outstandingPaise"] = outstanding(cur,o)
        return result


def assignment_status(cur, order_id, actor):
    return first(cur, """SELECT a.version AS "assignmentVersion", s.seen_at AS "seenAt",
                         h.order_id IS NOT NULL AS "shopReleased"
                         FROM m4_current_assignment a
                         LEFT JOIN assignment_seen s ON s.order_id=a.order_id AND s.assignment_version=a.version
                         LEFT JOIN shop_release h ON h.order_id=a.order_id AND h.assignment_version=a.version
                         WHERE a.order_id=%s AND a.assigned_rider=%s""", (order_id, actor))


@transaction.atomic
def see_assignment(actor, order_id, key, version, assignment, clock):
    """Lock like pickup/reassignment, without invalidating a shop's handover version."""
    with connection.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", (f"{actor}:seen:{key}",))
        order = scoped(cur, actor, "rider", order_id, write=True)
        current = assignment_status(cur, order_id, actor)
        if order["phase"] != "assigned" or not current or current["assignmentVersion"] != assignment:
            raise Denied(409, "assignment_changed")
        prior = first(cur, """SELECT order_id,assignment_version,expected_version FROM assignment_seen
                              WHERE rider_id=%s AND command_key=%s""", (actor, key))
        if prior:
            if (str(prior["order_id"]), prior["assignment_version"], prior["expected_version"]) != (
                    order_id, assignment, version):
                raise Denied(409, "key_conflict")
        elif order["fulfilment_version"] != version or current["seenAt"]:
            raise Denied(409, "stale_version")
        else:
            cur.execute("""INSERT INTO assignment_seen(order_id,assignment_version,rider_id,seen_at,
                           command_key,expected_version) VALUES (%s,%s,%s,%s,%s,%s)""",
                        (order_id, assignment, actor, clock(), key, version))
        return {"orderId": order_id, "assignmentVersion": assignment, "result": "assignment_seen"}


def code_for(o):
    value = keyed("delivery-code-v1", f"{o['id']}:{o['proof_id']}:{o['proof_nonce']}")
    return f"{int(value,16) % 1000000:06d}"


def require_delivery_profile():
    # Rehearsal staff verify delivery proof, never customer login challenges.
    if ((getattr(settings, "ODE_REHEARSAL", False) or getattr(settings, "ODE_PRIVATE", False))
            and settings.DELIVERY_SECRET and settings.WORKFORCE_WEB):
        return
    require_local()


def code_update(cur, order_id, now):
    cur.execute("""UPDATE delivery_task SET proof_id=%s, proof_nonce=%s, proof_expires=%s, issues=issues+1
                   WHERE order_id=%s""", (uuid4(),uuid4(),now+timedelta(seconds=settings.DELIVERY_CODE_SECONDS),order_id))


@transaction.atomic
def own_code(actor, order_id, clock):
    require_delivery_profile()
    with connection.cursor() as cur:
        o = scoped(cur,actor,"customer",order_id,write=True,proof=True)
        if not o["phase"] or not o["proof_nonce"] or o["phase"]=="delivered":
            return 409, {"error":"code_unavailable"}
        if o["proof_expires"] <= clock():
            cur.execute("UPDATE delivery_task SET proof_nonce=NULL WHERE order_id=%s",(order_id,))
            return 409, {"error":"code_expired"}
        return 200, {"proofId":o["proof_id"],"code":code_for(o),"expiresAt":o["proof_expires"]}


def assign(cur,o,target,now):
    if o["state"]=="delivered":
        raise Denied(409,"delivery_closed")
    if not any(g["site_id"]==o["site_id"] for g in grants(cur,target,"rider")):
        raise Denied(404,"rider_not_available")
    if str(o["rider_id"])==target:
        raise Denied(409,"already_assigned")
    if o.get("shop_id") and o["holder_id"] is None and first(cur,"""SELECT h.rider_id FROM shop_release h
            JOIN m4_current_assignment a ON a.order_id=h.order_id AND a.version=h.assignment_version
            WHERE h.order_id=%s""",(o["id"],)):
        raise Denied(409,"shop_receipt_pending")
    if o["rider_id"] is None:
        if o.get("shop_id"):
            cur.execute("""INSERT INTO delivery_task(order_id,shop_order_id,rider_id,phase,window_start)
                           VALUES (%s,%s,%s,'assigned',%s)""",(o["id"],o["id"],target,now))
        else:
            cur.execute("""INSERT INTO delivery_task(order_id,rider_id,phase,window_start)
                           VALUES (%s,%s,'assigned',%s)""",(o["id"],target,now))
        code_update(cur,o["id"],now)
        return "assigned"
    # Changing assignment never moves goods or transfers the old rider's cash.
    # Rotate a still-usable proof under the order lock, without extending its
    # original deadline or replenishing either per-order budget. Never revive
    # a consumed, expired or locked generation merely by changing assignee.
    cur.execute("""UPDATE delivery_task SET rider_id=%s,phase='assigned',proof_id=%s,
                   proof_nonce=CASE WHEN proof_nonce IS NOT NULL AND proof_expires>%s
                                    AND wrong_attempts<%s THEN %s::uuid ELSE NULL END
                   WHERE order_id=%s""",
                (target,uuid4(),now,settings.DELIVERY_MAX_ATTEMPTS,uuid4(),o["id"]))
    return "reassigned"


def renew_budget(cur,o,now):
    if now >= o["window_start"] + timedelta(seconds=settings.DELIVERY_BUDGET_SECONDS):
        cur.execute("UPDATE delivery_task SET wrong_attempts=0,issues=0,window_start=%s WHERE order_id=%s",
                    (now,o["id"]))
        o.update(wrong_attempts=0,issues=0,window_start=now)


def reissue(cur,o,now):
    if not o["phase"] or o["phase"]=="delivered":
        raise Denied(409,"code_unavailable")
    renew_budget(cur,o,now)
    if o["issues"]>=settings.DELIVERY_MAX_ISSUES or o["wrong_attempts"]>=settings.DELIVERY_MAX_ATTEMPTS:
        raise Denied(429,"code_limited")
    code_update(cur,o["id"],now)
    return "code_reissued"


def pickup(cur,o,actor,data):
    initial_shop = o.get("shop_id") is not None and o["holder_id"] is None
    if initial_shop != ("offerId" in data or "items" in data):
        raise Denied(409,"pickup_route_mismatch")
    if initial_shop:
        items = data["items"] if "items" in data else [{"offerId":data["offerId"],"quantity":data["quantity"]}]
        released = first(cur,"""SELECT h.offer_id FROM shop_release h JOIN m4_current_assignment a
            ON a.order_id=h.order_id AND a.version=h.assignment_version
            WHERE h.order_id=%s AND h.rider_id=%s""",(o["id"],actor))
        if not released or partner.manifest(partner.goods(cur,[o["id"]])[str(o["id"])]) != items:
            raise Denied(409,"shop_handover_required")
    if o["phase"]!="assigned" or data.get("fromRiderId") != (str(o["holder_id"]) if o["holder_id"] else None):
        raise Denied(409,"custody_mismatch")
    if "items" in data:
        cur.execute("""UPDATE delivery_task SET holder_id=%s,phase='in_transit',pickup_manifest=%s
                       WHERE order_id=%s""",(actor,Jsonb(data["items"]),o["id"]))
    else:
        cur.execute("UPDATE delivery_task SET holder_id=%s,phase='in_transit' WHERE order_id=%s",(actor,o["id"]))
    if initial_shop:
        return "shop_pickup"
    return "physical_transfer" if o["holder_id"] else "godown_pickup"


def doorstep(cur,o,actor,op,data,now):
    if o["holder_id"]!=actor or o["phase"] not in ("in_transit","failed"):
        raise Denied(409,"not_at_doorstep")
    if op=="collect":
        due = outstanding(cur,o)
        if not 0<data["amountPaise"]<=due:
            raise Denied(409,"collection_exceeds_due")
        cur.execute("""INSERT INTO cod_collection(ref,order_id,rider_id,amount_paise,collected_at)
                       VALUES (%s,%s,%s,%s,%s) ON CONFLICT(ref) DO NOTHING""",
                    (data["collectionRef"],o["id"],actor,data["amountPaise"],now))
        if not cur.rowcount:
            raise Denied(409,"collection_ref_used")
        if data["amountPaise"]==due:
            cur.execute("UPDATE tender SET state='collected' WHERE order_id=%s",(o["id"],))
        return 200,"cash_collected"
    if o["phase"]!="in_transit":
        raise Denied(409,"reattempt_required")
    if op=="fail":
        cur.execute("UPDATE delivery_task SET phase='failed' WHERE order_id=%s",(o["id"],))
        return 200,data["reason"]
    renew_budget(cur,o,now)
    if o["wrong_attempts"]>=settings.DELIVERY_MAX_ATTEMPTS or not o["proof_nonce"]:
        result = "code_unavailable"
    elif now>=o["proof_expires"]:
        result = "code_expired"
    elif str(o["proof_id"])!=data["proofId"] or not hmac.compare_digest(code_for(o),data["code"]):
        result = "wrong_proof"
    elif outstanding(cur,o):
        return 409,"payment_due"  # proof checked, not consumed; no physical handover yet
    else:
        cur.execute("""UPDATE delivery_task SET phase='delivered',holder_id=NULL,proof_nonce=NULL,
                       delivered_at=%s WHERE order_id=%s""",(now,o["id"]))
        return 200,"delivered"
    increment = int(result=="wrong_proof")
    erase = result=="code_expired" or o["wrong_attempts"]+increment>=settings.DELIVERY_MAX_ATTEMPTS
    cur.execute("""UPDATE delivery_task SET phase='failed',wrong_attempts=wrong_attempts+%s,
                   proof_nonce=CASE WHEN %s THEN NULL ELSE proof_nonce END WHERE order_id=%s""",
                (increment,erase,o["id"]))
    return 409,result


def cash_amounts(entry):
    actual = int(entry["acknowledgedPaise"])
    difference = entry["collectedPaise"] - actual
    entry.update(acknowledgedPaise=actual, differencePaise=difference, heldPaise=max(0,difference),
                 overagePaise=max(0,-difference))


def ledger(cur, order_id, rider=None):
    entries = rows(cur, """
        SELECT c.ref AS "collectionRef",c.rider_id AS "riderId",c.amount_paise AS "collectedPaise",
               coalesce(sum(a.actual_paise),0) AS "acknowledgedPaise"
        FROM cod_collection c LEFT JOIN cash_ack a ON a.collection_ref=c.ref
        WHERE c.order_id=%s AND (%s::uuid IS NULL OR c.rider_id=%s)
        GROUP BY c.ref ORDER BY c.ref""",(order_id,rider,rider))
    for entry in entries:
        cash_amounts(entry)
    return entries


@transaction.atomic
def cash_queue(actor, role, after):
    with connection.cursor() as cur:
        scope, params = visibility(cur,actor,role)
        restriction = " AND c.rider_id=%s" if role=="rider" else ""
        if role=="rider":
            params.append(actor)
        entries = rows(cur, "WITH scoped AS (" + VIEW + scope + """)
            SELECT c.order_id AS "orderId", c.ref AS "collectionRef", c.rider_id AS "riderId",
                   c.amount_paise AS "collectedPaise", coalesce(sum(h.actual_paise),0) AS "acknowledgedPaise"
            FROM scoped JOIN cod_collection c ON c.order_id=scoped.id
            LEFT JOIN cash_ack h ON h.collection_ref=c.ref
            WHERE true""" + restriction + """ AND (%s::uuid IS NULL OR c.ref>%s)
            GROUP BY c.ref ORDER BY c.ref LIMIT 51""", (*params,after,after))
        for entry in entries:
            cash_amounts(entry)
        return {"collections":entries[:50],"next":entries[49]["collectionRef"] if len(entries)>50 else None}


@transaction.atomic
def cash_view(actor,role,order_id):
    with connection.cursor() as cur:
        if role=="manager":
            scoped(cur,actor,role,order_id,write=False,completed=True)
            entries = ledger(cur,order_id)
        else:
            # A reassigned/finished task no longer confers address access. The
            # current site grant permits only the rider's own historical money.
            scope, params = visibility(cur,actor,"rider")
            if not first(cur,VIEW+scope+" AND p.id=%s AND EXISTS (SELECT 1 FROM cod_collection c WHERE c.order_id=p.id AND c.rider_id=%s)",
                         (*params,order_id,actor)):
                raise Denied(404,"not_found")
            entries = ledger(cur,order_id,actor)
        return {"orderId":order_id,"collections":entries}


def acknowledge(cur,o,actor,data,now):
    entries = ledger(cur,o["id"])
    entry = next((e for e in entries if str(e["collectionRef"])==data["collectionRef"]),None)
    if not entry:
        raise Denied(404,"not_found")
    if entry["riderId"]==actor:
        raise Denied(403,"independent_receiver_required")
    if entry["differencePaise"]<=0:
        raise Denied(409,"handover_closed")
    cur.execute("""INSERT INTO cash_ack(ref,collection_ref,manager_id,actual_paise,received_at)
                   VALUES (%s,%s,%s,%s,%s) ON CONFLICT(ref) DO NOTHING""",
                (data["handoverRef"],data["collectionRef"],actor,data["actualPaise"],now))
    if not cur.rowcount:
        raise Denied(409,"handover_ref_used")
    return "cash_acknowledged"


@transaction.atomic
def command(actor,role,order_id,op,key,data,clock):
    require_delivery_profile()
    # A plain digest of a six-digit proof would be an offline guessing oracle.
    digest = keyed("delivery-command",json.dumps([order_id,data],sort_keys=True))
    with connection.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",(f"{actor}:delivery:{op}:{key}",))
        o = scoped(cur,actor,role,order_id,write=True,completed=True,proof=op in ("deliver","reissue"))
        prior = first(cur,"""SELECT input_digest,http_status,acknowledgement FROM delivery_event
                        WHERE actor_id=%s AND operation=%s AND command_key=%s""",(actor,op,key))
        if prior:
            if digest!=prior["input_digest"]:
                raise Denied(409,"key_conflict")
            if role=="rider" and o["phase"]=="delivered" and not (op=="deliver" and prior["http_status"]==200):
                raise Denied(404,"not_found")
            return prior["http_status"],json.loads(prior["acknowledgement"])
        if role=="rider" and o["phase"]=="delivered":
            raise Denied(409,"delivery_closed")
        if data["expectedVersion"]!=o["fulfilment_version"]:
            raise Denied(409,"stale_version")
        now = clock()
        status = 200
        state = o["state"]
        if op=="assign":
            result = assign(cur,o,data["riderId"],now)
        elif op in ("pickup","shop-pickup"):
            result = pickup(cur,o,actor,data)
            state = "dispatched"
        elif op=="reissue":
            result = reissue(cur,o,now)
        elif op=="reattempt":
            if o["phase"]!="failed":
                raise Denied(409,"no_failed_attempt")
            cur.execute("UPDATE delivery_task SET phase='in_transit' WHERE order_id=%s",(order_id,))
            result = "reattempt_authorized"
        elif op=="handover":
            result = acknowledge(cur,o,actor,data,now)
        elif op in ("collect","deliver","fail"):
            status,result = doorstep(cur,o,actor,op,data,now)
            if result=="delivered":
                state="delivered"
        else:
            raise ValueError("unsupported delivery command")
        version = o["fulfilment_version"]+1
        cur.execute("UPDATE purchase SET state=%s,fulfilment_version=%s WHERE id=%s",(state,version,order_id))
        task = first(cur,"SELECT rider_id,holder_id,proof_id FROM delivery_task WHERE order_id=%s",(order_id,))
        ack = {"orderId":order_id,"state":state,"version":version,"result":result}
        if status!=200:
            ack["error"]=result
        cur.execute("""INSERT INTO delivery_event(actor_id,operation,command_key,input_digest,order_id,
            version,happened_at,reason,previous_rider,assigned_rider,previous_holder,holder_id,collection_ref,
            handover_ref,proof_id,http_status,acknowledgement) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            (actor,op,key,digest,order_id,version,now,result,o["rider_id"],task["rider_id"],
             o["holder_id"],task["holder_id"],data.get("collectionRef"),data.get("handoverRef"),
             task["proof_id"],status,Jsonb(ack)))
        return status,ack
