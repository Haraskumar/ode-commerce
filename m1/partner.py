"""Single-shop direct partner COD. No lot reservation or money movement on a shop reply."""
import hashlib
import json
from datetime import timedelta

from django.db import connection, transaction

from .checkout import MIN_TRAVEL, Denied, first, rows
from . import vendor

DELAY_NOTICES = {
    "en":"The partner shop needs time to confirm and prepare your order.",
    "gu":"ભાગીદાર દુકાનને આ ઓર્ડરની પુષ્ટિ અને તૈયારી માટે સમય જોઈએ છે.",
    "hi":"साझेदार दुकान को इस ऑर्डर की पुष्टि और तैयारी के लिए समय चाहिए।",
}
DELAY_NOTICE = DELAY_NOTICES["en"]


def sourcing(cur, items, site):
    if not any(not item["own_stock"] for item in items):
        return None
    if any(i["own_stock"] or i["seller"] != items[0]["seller"] for i in items):
        raise Denied(409, "godown_consolidation_required")
    item = items[0]
    terms = first(cur, """SELECT * FROM m4_service_terms(%s,%s)""", (site, item["seller"]))
    if not all(i["listed"] for i in items) or not terms:
        raise Denied(409, "refresh_cart")
    # live_items has already locked this offer against reports and competing accepts.
    stock = rows(cur,"SELECT offer_id,units FROM partner_availability WHERE offer_id=ANY(%s)",
                 ([i["offer"] for i in items],))
    available = {r["offer_id"]:r["units"] for r in stock}
    if any(available.get(i["offer"],0)<i["qty"] for i in items):
        raise Denied(409, "refresh_stock")
    return {"route":"shop_direct", "prepEstimateMinutes":terms["prep_minutes"],
            "responseMinutes":terms["response_minutes"], "notice":DELAY_NOTICE}


def lead(terms):
    return timedelta(minutes=terms["prepEstimateMinutes"] + terms["responseMinutes"]) + MIN_TRAVEL


REQUEST_COLUMNS = """p.id,p.state,p.fulfilment_version,r.seller_id,r.offer_id,r.site_id,r.respond_by,
           q.zone_id,s.starts_at,s.ends_at,l.product_label,l.pack_label,g.issuer_label,c.unit_paise,
           d.outcome,d.ready_at,d.delivery_eta,d.hold_detail,d.happened_at"""
REQUEST_TABLES = """
    FROM partner_request r JOIN purchase p ON p.id=r.order_id JOIN quote q ON q.id=p.quote_id
    JOIN slot s ON s.id=q.slot_id JOIN order_line l ON l.order_id=p.id AND l.offer_id=r.offer_id
    JOIN seller_group g ON g.id=l.group_id JOIN charge c ON c.line_id=l.id AND c.revision_id=p.effective_revision_id
    LEFT JOIN partner_decision d ON d.order_id=p.id
"""
REQUEST = "SELECT " + REQUEST_COLUMNS + REQUEST_TABLES


def shortage(cur, order):
    return first(cur, "SELECT version,happened_at FROM shortage_hold WHERE order_id=%s", (order,))


def current_outcome(row, now):
    if row.get("short_since"):
        return "stock_shortage"
    if row["state"] in ("packed","dispatched","delivered"):
        return {"packed":"ready","dispatched":"collected","delivered":"delivered"}[row["state"]]
    return row["outcome"] or ("late" if now >= row["respond_by"] else "pending")


def summary(row, now):
    return {"orderId":str(row["id"]), "offerId":str(row["offer_id"]), "sellerId":str(row["seller_id"]),
            "seller":row["issuer_label"], "name":row["product_label"], "pack":row["pack_label"],
            "unitPaise":row["unit_paise"], "quantity":1, "version":row["fulfilment_version"],
            "partnerState":current_outcome(row, now), "respondBy":row["respond_by"]}


def goods(cur, orders):
    grouped = {}
    for line in rows(cur,"""SELECT l.order_id,l.offer_id AS "offerId",c.qty AS quantity,
        l.product_label AS name,l.pack_label AS pack,c.unit_paise AS "unitPaise"
        FROM order_line l JOIN charge c ON c.line_id=l.id JOIN revision v ON v.id=c.revision_id AND v.seq=1
        WHERE l.order_id=ANY(%s::uuid[]) ORDER BY l.order_id,l.offer_id""",(orders,)):
        grouped.setdefault(str(line.pop("order_id")),[]).append(line | {"offerId":str(line["offerId"])})
    return grouped


def manifest(lines):
    return [{"offerId":l["offerId"],"quantity":l["quantity"]} for l in lines]


def project_items(lines):
    if len(lines)==1 and lines[0]["quantity"]==1:
        return lines[0]
    return {"items":lines}


@transaction.atomic
def queue(actor, after, clock, exceptions=False):
    with connection.cursor() as cur:
        now = clock()
        if exceptions:
            from .packing import visibility
            scope, params = visibility(cur, actor, "manager")
            where = """ WHERE ((p.state='received' AND
                (d.outcome <> 'accepted' OR (d.order_id IS NULL AND r.respond_by<=%s)))
                OR (h.order_id IS NOT NULL AND p.state IN ('received','confirmed','packed')))""" + scope
            params = [now, *params]
        else:
            where = " WHERE r.seller_id=ANY(%s) AND p.state<>'cancelled'"
            params = [vendor.grants(cur, actor)]
        review = ",review.reviewed_at" if exceptions else ""
        query = "SELECT "+REQUEST_COLUMNS+",h.happened_at AS short_since"+review+REQUEST_TABLES
        query += " LEFT JOIN shortage_hold h ON h.order_id=p.id"
        if exceptions:
            query += " LEFT JOIN followup_review review ON review.order_id=p.id AND review.report_version=h.version"
        page = rows(cur, query + where + " AND (%s::uuid IS NULL OR p.id>%s) ORDER BY p.id LIMIT 51",
                    (*params, after, after))
        contents = goods(cur,[row["id"] for row in page[:50]])
        requests = []
        for row in page[:50]:
            result = summary(row,now)
            for field in ("offerId","quantity","name","pack","unitPaise"):
                result.pop(field)
            result.update(project_items(contents[str(row["id"])]))
            if row["ready_at"] and not row["short_since"]:
                result.update(readyEstimate=row["ready_at"],deliveryEstimate=row["delivery_eta"])
            if exceptions:
                since = row["short_since"] or row["happened_at"] or row["respond_by"]
                if row["short_since"]:
                    result["reviewedAt"] = row["reviewed_at"]
                result.update(decidedAt=row["short_since"] or row["happened_at"], elapsedSeconds=max(0, int((now-since).total_seconds())))
                if row["hold_detail"]:
                    result["holdDetail"] = row["hold_detail"]
            requests.append(result)
        return {"requests":requests,"next":page[49]["id"] if len(page)>50 else None}


def scoped_request(cur, actor, order):
    sellers = vendor.grants(cur, actor)
    where = " WHERE p.id=%s AND r.seller_id=ANY(%s)"
    params = (order, sellers)
    if not first(cur, REQUEST + where + " FOR UPDATE OF p", params):
        raise Denied(404,"not_found")
    return first(cur, REQUEST + where, params)


@transaction.atomic
def report_shortage(actor, order, expected, key, clock):
    with connection.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",(f"{actor}:shortage:{key}",))
        request = scoped_request(cur, actor, order)
        prior = first(cur, "SELECT order_id,version FROM shop_shortage WHERE actor_id=%s AND command_key=%s",
                      (actor,key))
        if prior:
            if str(prior["order_id"])!=order or prior["version"]!=expected+1:
                raise Denied(409,"key_conflict")
        else:
            now = clock()
            if (request["fulfilment_version"]!=expected or shortage(cur,order)
                    or current_outcome(request,now) not in ("pending","accepted","ready")
                    or request["state"] not in ("received","confirmed","packed")
                    or first(cur,"SELECT 1 FROM shop_release WHERE order_id=%s",(order,))):
                raise Denied(409,"stale_request")
            cur.execute("""INSERT INTO shop_shortage(order_id,actor_id,version,command_key,happened_at)
                           VALUES (%s,%s,%s,%s,%s)""",(order,actor,expected+1,key,now))
            cur.execute("UPDATE purchase SET fulfilment_version=%s WHERE id=%s",(expected+1,order))
        return {"orderId":order,"version":expected+1,"result":"stock_shortage"}


@transaction.atomic
def review(actor, order, expected, key, clock):
    from .packing import visibility
    with connection.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",(f"{actor}:review:{key}",))
        scope, params = visibility(cur, actor, "manager")
        purchase = first(cur, """SELECT p.fulfilment_version FROM purchase p JOIN quote q ON q.id=p.quote_id
                              WHERE p.id=%s""" + scope + " FOR UPDATE OF p", (order,*params))
        if not purchase:
            raise Denied(404,"not_found")
        prior = first(cur,"SELECT order_id,expected_version FROM followup_review WHERE actor_id=%s AND command_key=%s",
                      (actor,key))
        if prior:
            if str(prior["order_id"])!=order or prior["expected_version"]!=expected:
                raise Denied(409,"key_conflict")
        else:
            if purchase["fulfilment_version"]!=expected:
                raise Denied(409,"stale_version")
            cur.execute("""INSERT INTO followup_review(order_id,report_version,expected_version,actor_id,reviewed_at,command_key)
                           SELECT order_id,version,%s,%s,%s,%s FROM active_report WHERE order_id=%s
                           ON CONFLICT DO NOTHING""",(expected,actor,clock(),key,order))
            if cur.rowcount!=1:
                raise Denied(409,"stale_request")
        return {"orderId":order,"result":"reviewed"}


def lock_supply(cur, order, actor):
    offer = first(cur, "SELECT * FROM m4_decision_offer(%s,%s)", (order,actor))
    if not offer:
        raise Denied(404, "not_found")
    return offer


def acknowledge(order, decision):
    accepted = decision["outcome"] == "accepted"
    return {"orderId":order, "version":decision["version"], "partnerState":decision["outcome"],
            "state":"confirmed" if accepted else "received", "onHold":not accepted,
            "readyEstimate":decision["ready_at"], "deliveryEstimate":decision["delivery_eta"]}


@transaction.atomic
def decide(actor, order, operation, expected, minutes, key, clock):
    digest = hashlib.sha256(json.dumps([order,operation,expected,minutes]).encode()).hexdigest()
    with connection.cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",(f"{actor}:partner-decision:{key}",))
        request = scoped_request(cur, actor, order)
        if request["state"]=="cancelled" or shortage(cur,order):
            raise Denied(409,"order_closed")
        prior = first(cur, "SELECT * FROM partner_decision WHERE actor_id=%s AND command_key=%s",(actor,key))
        if prior:
            if prior["digest"] != digest:
                raise Denied(409,"key_conflict")
            return acknowledge(order, prior)
        if request["fulfilment_version"] != expected or request["state"] != "received" or request["outcome"]:
            raise Denied(409,"stale_request")
        offer = lock_supply(cur, order, actor)
        service = first(cur,"SELECT * FROM m4_service_terms(%s,%s)",(request["site_id"],request["seller_id"]))
        short = first(cur,"""SELECT 1 FROM order_line l JOIN purchase p ON p.id=l.order_id
            JOIN charge c ON c.line_id=l.id AND c.revision_id=p.effective_revision_id
            LEFT JOIN partner_availability a ON a.offer_id=l.offer_id
            LEFT JOIN partner_free_stock v ON v.offer_id=l.offer_id WHERE l.order_id=%s AND
            (coalesce(v.units,0)<c.qty OR coalesce(a.units,0)<c.qty) LIMIT 1""",(order,))
        now = clock()
        ready = eta = hold_detail = None
        if now >= request["respond_by"]:
            outcome = "late"
        elif operation == "decline":
            outcome = "declined"
        elif not service or not offer["listed"] or short:
            outcome = "stock_shortage"
            hold_detail = "service_withdrawn" if not service else "offer_unlisted" if not offer["listed"] else None
        else:
            ready = now + timedelta(minutes=minutes)
            eta = max(request["starts_at"], ready + MIN_TRAVEL)
            outcome = "accepted" if eta <= request["ends_at"] else "window_unavailable"
            if outcome != "accepted":
                ready = eta = None
        decision = first(cur,"""INSERT INTO partner_decision(order_id,actor_id,command_key,digest,happened_at,
            outcome,ready_at,delivery_eta,version,hold_detail) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING *""",
            (order,actor,key,digest,now,outcome,ready,eta,expected+1,hold_detail))
        cur.execute("UPDATE purchase SET state=%s,fulfilment_version=%s WHERE id=%s",
                    ("confirmed" if outcome=="accepted" else "received", expected+1, order))
        return acknowledge(order, decision)


HOLD_NOTICE = {
    "en":"Order on hold. The shop cannot fulfil the original request. Staff will call before changing your bill.",
    "gu":"ઓર્ડર અટકાવેલો છે. દુકાન મૂળ વિનંતી પૂરી કરી શકતી નથી. બિલ બદલતાં પહેલાં કર્મચારી ફોન કરશે.",
    "hi":"ऑर्डर रुका हुआ है। दुकान मूल अनुरोध पूरा नहीं कर सकती। बिल बदलने से पहले कर्मचारी फ़ोन करेंगे।",
}


def customer_state(cur, order, lang, now):
    row = first(cur, REQUEST + " WHERE p.id=%s", (order,))
    if row["state"] == "cancelled":
        return {"partnerState":"cancelled","onHold":False,"notice":None,"deliveryEstimate":None}
    if shortage(cur,order):
        return {"partnerState":"stock_shortage","onHold":True,"notice":HOLD_NOTICE[lang],
                "exceptionOwner":"site_manager","deliveryEstimate":None}
    outcome = current_outcome(row, now)
    if outcome == "pending":
        return {"notice":DELAY_NOTICES[lang]}
    if row["outcome"]=="accepted":
        return {"partnerState":outcome,"onHold":False,"notice":None,
                "readyEstimate":row["ready_at"],"deliveryEstimate":row["delivery_eta"]}
    return {"partnerState":outcome,"onHold":True,"notice":HOLD_NOTICE[lang],
            "exceptionOwner":"site_manager","deliveryEstimate":None}
