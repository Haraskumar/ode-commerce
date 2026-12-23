from dataclasses import dataclass
from functools import wraps
import json
import re
import unicodedata
from uuid import UUID, uuid4

from django.conf import settings
from django.core.exceptions import RequestDataTooBig
from django.db import DatabaseError, InterfaceError, OperationalError, connection, transaction
from django.http import JsonResponse
from django.urls import path
from django.utils import timezone
from django.views.decorators.cache import never_cache

from . import addresses, delivery, direct, identity, packing, partner, shopping, vendor, workforce
from .checkout import Denied, first, submit
from .daily_cod import daily_cod
from .web_config import DEMO_PHONE


@dataclass(frozen=True)
class SyntheticActor:
    principal_id: UUID


@dataclass(frozen=True)
class SyntheticStaff:
    principal_id: UUID  # Role, site and assignment are always read from PostgreSQL.


@dataclass(repr=False)
class LocalSessionChannel:
    """In-process test transport. Not a header, cookie, request field or customer selector."""
    grant: identity.SessionGrant | None = None


def local_channel(request):
    identity.require_local()
    channel = request.META.get("ode.local_session")
    if not isinstance(channel, LocalSessionChannel):
        raise Denied(401, "unauthenticated")
    return channel


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate field")
        result[key] = value
    return result


def api(*methods, private=True, query=False, failure="request_failed", staff=False):
    def decorate(view):
        @wraps(view)
        def handle(request, **path_params):
            # Only a trusted in-process harness supplies these objects, never HTTP headers.
            actor = request.META.get("ode.synthetic_actor")
            channel = request.META.get("ode.local_session")
            fixture_actor = (getattr(settings, "M1_ALLOW_SYNTHETIC_ACTOR", False)
                             and isinstance(actor, SyntheticActor) and channel is None)
            session_request = (identity.local_enabled() and actor is None
                               and isinstance(channel, LocalSessionChannel) and channel.grant is not None)
            workforce_request = staff and settings.WORKFORCE_WEB and hasattr(request,"workforce_token")
            if staff:
                supplied = request.META.get("ode.staff_actor")
                fixture_actor = (getattr(settings, "M2_ALLOW_SYNTHETIC_STAFF", False)
                                 and not settings.WORKFORCE_WEB
                                 and not getattr(settings, "ODE_BROWSER_DEMO", False)
                                 and actor is None and channel is None and isinstance(supplied, SyntheticStaff))
                actor, session_request = supplied, False
            if not (settings.ODE_DISPOSABLE or getattr(settings, "ODE_REHEARSAL", False)
                    or (getattr(settings, "ODE_PRIVATE", False) and settings.WORKFORCE_WEB)) or (
                    private and not (fixture_actor or session_request or workforce_request)):
                return JsonResponse({"error": "unauthenticated"}, status=401)
            if request.method not in methods:
                return JsonResponse({"error": "method_not_allowed"}, status=405)
            try:
                if request.GET and not (query and request.method == "GET"):
                    raise ValueError("unexpected query fields")
                clock = request.META.get("ode.clock", timezone.now)
                if workforce_request:
                    # Keep the identity and live session locks through authorization,
                    # replay lookup and the entire operator transaction.
                    with transaction.atomic(), connection.cursor() as cur:
                        passive = request.method == "GET" and request.headers.get("X-ODE-Refresh") == "passive"
                        account, _ = workforce.resolve(cur, request.workforce_token, passive=passive)
                        status, body = view(request,account["principal_id"],clock,**path_params)
                elif private and session_request:
                    with transaction.atomic():
                        principal = identity.resolve_session(channel.grant.token, clock)
                        status, body = view(request, principal, clock, **path_params)
                else:
                    status, body = view(request, actor.principal_id if private else None, clock, **path_params)
                return JsonResponse(body, status=status)
            except (ValueError, RecursionError, RequestDataTooBig):
                return JsonResponse({"error": "invalid_request"}, status=400)
            except Denied as exc:
                if exc.status==503:
                    request.ode_category = "verification_or_key_unavailable"
                return JsonResponse(exc.body, status=exc.status)
            except DatabaseError as exc:
                code = getattr(exc.__cause__, "sqlstate", None)
                transient = (code in ("40001", "40P01", "55P03") or (code or "").startswith("08")
                             or (code is None and isinstance(exc, (InterfaceError, OperationalError))))
                request.ode_category = "database_retryable" if transient else "database_rejected"
                return JsonResponse({"error": "unavailable" if transient else failure,
                                     "reference": getattr(request,"ode_reference",None) or str(uuid4())}, status=503 if transient else 500)
        return handle
    return decorate


def body(request, *fields, manifest=False):
    if request.content_type != "application/json" or len(request.body) > 4096:
        raise ValueError("invalid request body")
    data = json.loads(request.body.decode("utf-8"), object_pairs_hook=unique_fields)
    if manifest and isinstance(data,dict) and "items" in data:
        fields = [f for f in fields if f not in ("offerId","quantity")] + ["items"]
        items = data["items"]
        if not isinstance(items,list) or not items:
            raise ValueError("empty physical manifest")
        for item in items:
            if not isinstance(item,dict) or set(item)!={"offerId","quantity"}:
                raise ValueError("invalid physical item")
            item["offerId"] = identifier(item["offerId"])
            positive_int(item["quantity"])
        items.sort(key=lambda i:i["offerId"])
        if len({i["offerId"] for i in items})!=len(items):
            raise ValueError("duplicate physical item")
    if not isinstance(data, dict) or set(data) != set(fields):
        raise ValueError("unexpected fields")
    return data


def physical_items(data):
    if "items" in data:
        return data["items"]
    if positive_int(data["quantity"]) != 1:
        raise ValueError("use items for multi-unit receipt")
    return [{"offerId":identifier(data["offerId"]),"quantity":1}]


def identifier(value):
    if not isinstance(value, str):
        raise ValueError("invalid identifier")
    return str(UUID(value))


def positive_int(value):
    if type(value) is not int or not 0 < value <= shopping.MAX_QUANTITY:
        raise ValueError("invalid integer")
    return value


def command_key(request):
    key = request.headers.get("Idempotency-Key", "")
    if "," in key or not re.fullmatch(r"[!-~]{1,128}", key):
        raise ValueError("bad header")
    return key


@never_cache
@api("GET", "POST", query=True, failure="checkout_failed")
def checkout(request, actor, clock):
    if request.method == "GET":
        local_channel(request)
        params = query_fields(request, {"after", "limit"})
        after = identifier(params["after"]) if "after" in params else None
        return 200, shopping.order_history(actor, page_size(params), after)
    key = command_key(request)
    data = body(request, "quoteId", "cartVersion", "method")
    if data["method"] != "cod":
        raise ValueError("bad method")
    data["quoteId"] = identifier(data["quoteId"])
    positive_int(data["cartVersion"])
    return submit(actor, key, data, clock)


def valid_text(value):
    # Keep multilingual text (including joiners); controls and lone surrogates
    # are not valid catalogue/locality inputs and must never reach the adapter.
    return (isinstance(value, str) and len(value) <= 128
            and all(unicodedata.category(ch) not in ("Cc", "Cs") for ch in value))


def query_fields(request, allowed):
    params = request.GET
    if (set(params) - allowed or any(len(v) != 1 or not valid_text(v[0]) for _, v in params.lists())
            or params.get("after") == ""):
        raise ValueError("invalid query")
    return params


def page_size(params):
    limit = int(params.get("limit", "20"))
    if not 1 <= limit <= 50:
        raise ValueError("invalid page size")
    return limit


@api("GET", private=False, query=True)
def site_info(request, _actor, _clock):
    params = query_fields(request, {"siteId"})
    return 200, shopping.site_area(identifier(params.get("siteId")))


@api("GET", private=False, query=True)
def catalogue(request, _actor, clock, offer_id=None, categories=False):
    allowed = {"siteId", "lang", "source"}
    if not offer_id:
        allowed.update(("limit", "after"))
        if not categories:
            allowed.update(("q", "category"))
    params = query_fields(request, allowed)
    lang = params.get("lang", "en")
    limit = page_size(params)
    if lang not in ("en", "gu", "hi") or params.get("source","godown") not in ("godown","partner"):
        raise ValueError("invalid search")
    after = params.get("after")
    if after and not categories:
        after = identifier(after)
    return 200, shopping.catalogue(identifier(params.get("siteId")), clock(), lang=lang, limit=limit,
                                   query=params.get("q", ""), category=params.get("category", ""),
                                   after=after, offer=identifier(offer_id) if offer_id else None,
                                   categories=categories, partner_source=params.get("source") == "partner")


@api("GET", "POST", query=True)
def carts(request, actor, clock):
    if request.method == "GET":
        params = query_fields(request, {"after", "limit"})
        after = identifier(params["after"]) if "after" in params else None
        return 200, shopping.list_carts(actor, page_size(params), after)
    return 201, shopping.open_cart(actor, identifier(body(request, "siteId")["siteId"]), clock())


@api("GET")
def cart_detail(request, actor, clock, cart_id):
    return 200, shopping.get_cart(actor, identifier(cart_id), clock())


@api("POST")
def add_item(request, actor, clock, cart_id):
    data = body(request, "offerId", "cartVersion", "quantity")
    return 200, shopping.edit_line(actor, identifier(cart_id), identifier(data["offerId"]),
                                   positive_int(data["cartVersion"]), "POST", positive_int(data["quantity"]), clock())


@api("PUT", "DELETE")
def change_item(request, actor, clock, cart_id, offer_id):
    data = body(request, "cartVersion", "quantity") if request.method == "PUT" else body(request, "cartVersion")
    qty = positive_int(data["quantity"]) if request.method == "PUT" else None
    return 200, shopping.edit_line(actor, identifier(cart_id), identifier(offer_id),
                                   positive_int(data["cartVersion"]), request.method, qty, clock())


@api("POST")
def quote(request, actor, clock, addressed=False):
    fields = ["addressId","addressVersion"] if addressed else []
    data = body(request, "cartId", "cartVersion", "delivery", "locality", *fields)
    if settings.ODE_BROWSER_DEMO and not addressed:
        raise Denied(409,"address_required")
    locality = data["locality"]
    if data["delivery"] != "immediate" or not valid_text(locality) or not locality.strip():
        raise ValueError("invalid delivery request")
    return 201, shopping.issue_quote(actor, identifier(data["cartId"]), positive_int(data["cartVersion"]),
                                     locality, clock, identifier(data["addressId"]) if addressed else None,
                                     positive_int(data["addressVersion"]) if addressed else None)


@api("GET")
def quote_detail(request, actor, clock, quote_id):
    return 200, shopping.get_quote(actor, identifier(quote_id))


@api("POST", private=False)
def login_challenge(request, _actor, clock):
    local_channel(request)
    data = body(request, "phone", "purpose")
    # Only this request's fictional delivery, never a mailbox lookup endpoint.
    display = (getattr(settings, "ODE_BROWSER_DEMO", False) and settings.ODE_DISPLAY_TEST_CODE
               and request.META.get("ode.demo_browser") is True and data["phone"] == DEMO_PHONE)
    delivery = identity.LocalMailbox() if display else None
    result = identity.challenge(data["phone"], data["purpose"], request.META.get("REMOTE_ADDR"), clock,
                                delivery=delivery)
    if display:
        result["fictionalDemoCode"] = delivery.take(DEMO_PHONE, result["challengeId"])
    return 202, result


@api("POST", private=False)
def login_verify(request, _actor, clock):
    channel = local_channel(request)
    data = body(request, "challengeId", "purpose", "code")
    previous = channel.grant.token if channel.grant else None
    channel.grant = identity.verify(identifier(data["challengeId"]), data["purpose"], data["code"], clock, previous)
    return 200, {"authenticated": True}


@api("POST", private=False)
def sign_out(request, _actor, clock):
    channel = local_channel(request)
    body(request)
    if channel.grant:
        identity.logout(channel.grant.token, clock)
        channel.grant = None
    return 200, {"authenticated": False}


@api("GET", query=True)
@transaction.atomic
def order_detail(request, actor, clock, order_id):
    with connection.cursor() as cur:
        owner = shopping.customer(cur, actor)
        order = first(cur, """SELECT p.state,p.fulfilment_version,r.response,k.phase,d.phase AS delivery_phase,d.delivered_at,
                              (SELECT coalesce(sum(c.amount_paise),0) FROM cod_collection c WHERE c.order_id=p.id) AS cash
                              FROM purchase p
                              JOIN command_result r ON r.order_id=p.id
                              LEFT JOIN packing k ON k.order_id=p.id
                              LEFT JOIN delivery_task d ON d.order_id=p.id
                              WHERE p.id=%s AND p.customer_id=%s FOR SHARE OF p""",
                      (identifier(order_id), owner["id"]))
        if not order:
            raise Denied(404, "not_found")
        result = {**json.loads(order["response"]), "state": order["state"]}
        lang = query_fields(request, {"lang"}).get("lang", "en")
        if lang not in ("en","gu","hi"):
            raise ValueError("invalid language")
        if result.get("route") == "shop_direct":
            result["originalDeliveryEstimate"] = result["deliveryEstimate"]
            result.update(partner.customer_state(cur, order_id, lang, clock()))
        if order["fulfilment_version"] > 1:
            result["version"] = order["fulfilment_version"]
        if order["phase"] == "hold":
            result["notice"] = "Packing paused. Staff will call about the affected items."
        if order["state"] == "cancelled":
            result.update(payment="not_due",feePaise=0,payablePaise=0)
        if order["delivery_phase"]:
            cash = int(order["cash"])
            result.update(deliveryTask=order["delivery_phase"],cashCollectedPaise=cash,
                          outstandingPaise=result["payablePaise"]-cash)
            if cash:
                result["payment"] = "collected" if not result["outstandingPaise"] else "partially_collected"
            if order["delivered_at"]:
                result["deliveredAt"] = order["delivered_at"]
            if order["delivery_phase"]=="failed":
                result["notice"] = "Delivery attempt unsuccessful. The manager will arrange follow-up."
        return 200, result


@api("GET", staff=True, query=True)
def packing_read(request, actor, clock, role, order_id=None):
    params = query_fields(request, set() if order_id else {"after"})
    if order_id:
        return 200, packing.detail(actor, role, identifier(order_id))
    after = identifier(params["after"]) if "after" in params else None
    return 200, packing.queue(actor, role, after)


@api("POST", staff=True)
def packing_write(request, actor, clock, order_id, operation):
    fields = {"assign":{"packerId"}, "pick":{"reservationId","binRef"},
              "hold":{"reservationId","reason"}, "complete":packing.CHECKS}
    data = body(request, "expectedVersion", *fields[operation])
    positive_int(data["expectedVersion"])
    for field in ("packerId","reservationId"):
        if field in data:
            data[field] = identifier(data[field])
    if operation=="pick" and (not isinstance(data["binRef"],str)
                              or not re.fullmatch(r"[A-Za-z0-9_-]{1,32}",data["binRef"])):
        raise ValueError("invalid bin")
    if operation=="hold" and data["reason"] not in ("shortage","damaged","expired"):
        raise ValueError("invalid exception")
    if operation=="complete" and any(type(data[k]) is not bool for k in packing.CHECKS):
        raise ValueError("invalid checklist")
    role = "manager" if operation=="assign" else "packer"
    result = packing.command(actor,role,identifier(order_id),operation,command_key(request),data,clock)
    return (409 if "error" in result else 200), result


@api("POST")
def cancel_order(request, actor, clock, order_id):
    data = body(request, "expectedVersion")
    positive_int(data["expectedVersion"])
    return 200, packing.command(actor,"customer",identifier(order_id),"cancel",command_key(request),data,clock)


@never_cache
@api("GET", staff=True, query=True)
def delivery_read(request, actor, clock, role, order_id=None, history=False, cash=False):
    params = query_fields(request, set() if order_id else {"after"})
    if order_id:
        read = delivery.cash_view if cash else delivery.detail
        return 200, read(actor,role,identifier(order_id))
    after = identifier(params["after"]) if "after" in params else None
    if cash:
        return 200, delivery.cash_queue(actor,role,after)
    return 200, delivery.queue(actor,role,after,history)


@api("POST", staff=True)
def delivery_write(request, actor, clock, order_id, role, operation):
    fields = {"assign":["riderId"], "pickup":["fromRiderId","received"], "fail":["reason"],
              "shop-pickup":["offerId","quantity","received"],
              "collect":["amountPaise","collectionRef"], "deliver":["proofId","code"], "reattempt":[],
              "handover":["actualPaise","collectionRef","handoverRef"]}
    data = body(request,"expectedVersion",*fields[operation],manifest=operation=="shop-pickup")
    positive_int(data["expectedVersion"])
    for field in ("riderId","proofId","collectionRef","handoverRef","fromRiderId","offerId"):
        if field in data and not (field=="fromRiderId" and data[field] is None):
            data[field] = identifier(data[field])
    if operation=="shop-pickup":
        physical_items(data)
    if operation in ("pickup","shop-pickup") and data["received"] is not True:
        raise ValueError("physical receipt required")
    if operation=="fail" and data["reason"] not in ("customer_unavailable","customer_refused","payment_unavailable"):
        raise ValueError("unsupported reason")
    if operation=="deliver" and (not isinstance(data["code"],str) or not re.fullmatch(r"[0-9]{6}",data["code"])):
        raise ValueError("invalid proof")
    for field, minimum in (("actualPaise",0),("amountPaise",1)):
        if field in data and (type(data[field]) is not int or not minimum<=data[field]<2**63):
            raise ValueError("invalid amount")
    return delivery.command(actor,role,identifier(order_id),operation,command_key(request),data,clock)


@never_cache
@api("POST", staff=True)
def see_assignment(request, actor, clock, order_id):
    data = body(request, "expectedVersion", "assignmentVersion")
    return 200, delivery.see_assignment(actor, identifier(order_id), command_key(request),
                                        positive_int(data["expectedVersion"]),
                                        positive_int(data["assignmentVersion"]), clock)


@never_cache
@api("GET","POST")
def customer_delivery_code(request, actor, clock, order_id):
    # The code is customer-visible only through a verified local session (including browser cookie).
    if not isinstance(request.META.get("ode.local_session"), LocalSessionChannel):
        raise Denied(401,"unauthenticated")
    order_id = identifier(order_id)
    if request.method=="GET":
        return delivery.own_code(actor,order_id,clock)
    data = body(request,"expectedVersion")
    positive_int(data["expectedVersion"])
    return delivery.command(actor,"customer",order_id,"reissue",command_key(request),data,clock)


@never_cache
@api("GET", staff=True, query=True)
def vendor_offers(request, actor, clock):
    params = query_fields(request, {"after", "limit"})
    after = identifier(params["after"]) if "after" in params else None
    return 200, vendor.offers(actor, after, page_size(params))


@never_cache
@api("PUT", staff=True)
def vendor_availability(request, actor, clock, offer_id):
    data = body(request, "expectedVersion", "indicativeQuantity")
    quantity, version = data["indicativeQuantity"], data["expectedVersion"]
    if type(quantity) is not int or not 0 <= quantity <= shopping.MAX_QUANTITY:
        raise ValueError("invalid indicative quantity")
    if type(version) is not int or not 0 <= version < 2**63 - 1:
        raise ValueError("invalid availability version")
    return 200, vendor.report(actor, identifier(offer_id), version, quantity, command_key(request), clock)


@never_cache
@api("GET", staff=True, query=True)
def partner_queue(request, actor, clock, exceptions=False):
    params = query_fields(request, {"after"})
    return 200, partner.queue(actor, identifier(params["after"]) if "after" in params else None, clock, exceptions)


@never_cache
@api("POST", staff=True)
def partner_reply(request, actor, clock, order_id, operation):
    fields = ["prepMinutes"] if operation == "accept" else []
    data = body(request, "expectedVersion", *fields)
    minutes = positive_int(data["prepMinutes"]) if fields else None
    if minutes and minutes > 1440:
        raise ValueError("invalid preparation time")
    result = partner.decide(actor, identifier(order_id), operation, positive_int(data["expectedVersion"]),
                            minutes, command_key(request), clock)
    return (200 if result["partnerState"] in ("accepted","declined") else 409), result


@api("POST", staff=True)
def shop_ready(request, actor, clock, order_id):
    data = body(request, "offerId", "quantity", "packedAndChecked", "expectedVersion",manifest=True)
    if data["packedAndChecked"] is not True:
        raise ValueError("one checked packed unit required")
    return 200, direct.ready(actor, identifier(order_id), positive_int(data["expectedVersion"]),
                             physical_items(data), command_key(request), clock)


@never_cache
@api("GET","POST", staff=True)
def shop_collection(request, actor, clock, order_id):
    order = identifier(order_id)
    if request.method == "GET":
        return 200, direct.collection(actor, order)
    data = body(request, "expectedVersion", "offerId", "quantity", "riderId", "handedOver",manifest=True)
    if data["handedOver"] is not True:
        raise ValueError("physical shop handover required")
    return 200, direct.release(actor, order, positive_int(data["expectedVersion"]), physical_items(data),
                               identifier(data["riderId"]), command_key(request), clock)


@never_cache
@api("GET", staff=True)
def daily_cash_report(request, actor, clock):
    return 200, daily_cod(actor, clock)


@never_cache
@api("GET", staff=True, query=True)
def direct_followup(request, actor, clock):
    params = query_fields(request, {"after"})
    after = identifier(params["after"]) if "after" in params else None
    return 200, delivery.direct_followup(actor, after, clock)


@never_cache
@api("GET",query=True)
def address_book(request, actor, clock):
    params = query_fields(request, {"after"})
    page = addresses.book(actor, identifier(params["after"]) if "after" in params else None)
    return 200, page | {"checkoutScope":identity.keyed("checkout-owner",str(actor))}


@never_cache
@api("PUT","DELETE")
def address_write(request, actor, clock, address_id):
    if request.method=="DELETE":
        version = positive_int(body(request,"expectedVersion")["expectedVersion"])
        return 200, addresses.remove(actor,identifier(address_id),version)
    data = body(request,"siteId","locality","address","landmark","contact","saved","expectedVersion")
    expected = data["expectedVersion"]
    if type(data["saved"]) is not bool or type(expected) is not int or not 0 <= expected < 2**31-1:
        raise ValueError("invalid destination")
    fields = {"address":addresses.clean(data["address"],240), "landmark":addresses.clean(data["landmark"],120,False),
              "contact":addresses.clean(data["contact"],120)}
    return 200, addresses.write(actor,identifier(address_id),expected,identifier(data["siteId"]),
                                addresses.clean(data["locality"],128),data["saved"],fields)


@never_cache
@api("GET")
@transaction.atomic
def owner_stop(request, actor, clock, order_id):
    with connection.cursor() as cur:
        shopping.customer(cur,actor)
        stop = first(cur,"SELECT * FROM m6_owner_stop(%s,%s)",(identifier(order_id),actor))
        if not stop:
            raise Denied(404,"not_found")
        return 200, {"locality":stop["locality"],**addresses.unpack(stop)}


@api("GET", staff=True)
def intake_status(request, actor, clock):
    from .intake import manager
    return 200, {"sites":manager(actor)}


@api("POST", staff=True)
def followup_action(request,actor,clock,order_id,command):
    expected = positive_int(body(request,"expectedVersion")["expectedVersion"])
    return 200, command(actor,identifier(order_id),expected,command_key(request),clock)


operator_patterns = [
    path("v1/vendor/requests/<str:order_id>/shortage",followup_action,{"command":partner.report_shortage}),
    path("v1/staff/followup/<str:order_id>/review",followup_action,{"command":partner.review}),
    path("v1/staff/intake", intake_status),
    path("v1/staff/direct-followup", direct_followup),
    path("v1/staff/delivery/daily-cod", daily_cash_report),
    path("v1/vendor/requests/<str:order_id>/collection", shop_collection),
    path("v1/vendor/requests/<str:order_id>/ready", shop_ready),
    path("v1/vendor/requests", partner_queue),
    path("v1/staff/partner-exceptions", partner_queue, {"exceptions":True}),
    *[path("v1/vendor/requests/<str:order_id>/"+op, partner_reply, {"operation":op}) for op in ("accept","decline")],
    path("v1/vendor/offers", vendor_offers),
    path("v1/vendor/offers/<str:offer_id>/availability", vendor_availability),
    path("v1/staff/delivery/orders",delivery_read,{"role":"manager"}),
    path("v1/staff/delivery/tasks",delivery_read,{"role":"rider"}),
    path("v1/staff/delivery/tasks/<str:order_id>/seen", see_assignment),
    path("v1/staff/delivery/history",delivery_read,{"role":"rider","history":True}),
    *[path("v1/staff/delivery/"+group+"/cash",delivery_read,{"role":role,"cash":True})
      for group,role in (("orders","manager"),("tasks","rider"))],
    *[path("v1/staff/delivery/"+group+"/<str:order_id>",delivery_read,{"role":role})
      for group,role in (("orders","manager"),("tasks","rider"))],
    *[path("v1/staff/delivery/"+group+"/<str:order_id>/cash",delivery_read,{"role":role,"cash":True})
      for group,role in (("orders","manager"),("tasks","rider"))],
    *[path("v1/staff/delivery/orders/<str:order_id>/"+op,delivery_write,{"role":"manager","operation":op})
      for op in ("assign","reattempt","handover")],
    *[path("v1/staff/delivery/tasks/<str:order_id>/"+op,delivery_write,{"role":"rider","operation":op})
      for op in ("pickup","shop-pickup","collect","deliver","fail")],
    path("v1/staff/packing/orders", packing_read, {"role":"manager"}),
    path("v1/staff/packing/orders/<str:order_id>", packing_read, {"role":"manager"}),
    path("v1/staff/packing/orders/<str:order_id>/assign", packing_write, {"operation":"assign"}),
    path("v1/staff/packing/tasks", packing_read, {"role":"packer"}),
    path("v1/staff/packing/tasks/<str:order_id>", packing_read, {"role":"packer"}),
    *[path("v1/staff/packing/tasks/<str:order_id>/"+op, packing_write, {"operation":op})
      for op in ("pick","hold","complete")],
]

urlpatterns = [
    *operator_patterns,
    path("v1/orders/<str:order_id>/destination", owner_stop),
    path("v1/addresses", address_book),
    path("v1/addresses/<str:address_id>", address_write),
    path("v1/address-quotes", quote, {"addressed":True}),
    path("v1/orders/<str:order_id>/delivery-code",customer_delivery_code),
    path("v1/orders/<str:order_id>/cancel", cancel_order),
    path("v1/auth/customer/challenges", login_challenge),
    path("v1/auth/customer/verify", login_verify),
    path("v1/auth/logout", sign_out),
    path("v1/site", site_info),
    path("v1/catalogue", catalogue),
    path("v1/catalogue/categories", catalogue, {"categories": True}),
    path("v1/catalogue/<str:offer_id>", catalogue),
    path("v1/carts", carts),
    path("v1/carts/<str:cart_id>", cart_detail),
    path("v1/carts/<str:cart_id>/items", add_item),
    path("v1/carts/<str:cart_id>/items/<str:offer_id>", change_item),
    path("v1/quotes", quote),
    path("v1/quotes/<str:quote_id>", quote_detail),
    path("v1/orders", checkout),
    path("v1/orders/<str:order_id>", order_detail),
]
