from dataclasses import dataclass
from functools import wraps
import json
import re
import unicodedata
from uuid import UUID, uuid4

from django.conf import settings
from django.core.exceptions import RequestDataTooBig
from django.db import DatabaseError, InterfaceError, OperationalError
from django.http import JsonResponse
from django.urls import path
from django.utils import timezone

from . import shopping
from .checkout import Denied, submit


@dataclass(frozen=True)
class SyntheticActor:
    principal_id: UUID


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate field")
        result[key] = value
    return result


def api(*methods, private=True, query=False, failure="request_failed"):
    def decorate(view):
        @wraps(view)
        def handle(request, **path_params):
            # Only a trusted in-process harness supplies these objects, never HTTP headers.
            actor = request.META.get("ode.synthetic_actor")
            if not getattr(settings, "M1_ALLOW_SYNTHETIC_ACTOR", False) or (
                    private and not isinstance(actor, SyntheticActor)):
                return JsonResponse({"error": "unauthenticated"}, status=401)
            if request.method not in methods:
                return JsonResponse({"error": "method_not_allowed"}, status=405)
            try:
                if request.GET and not (query and request.method == "GET"):
                    raise ValueError("unexpected query fields")
                clock = request.META.get("ode.clock", timezone.now)
                status, body = view(request, actor.principal_id if private else None, clock, **path_params)
                return JsonResponse(body, status=status)
            except (ValueError, RecursionError, RequestDataTooBig):
                return JsonResponse({"error": "invalid_request"}, status=400)
            except Denied as exc:
                return JsonResponse(exc.body, status=exc.status)
            except DatabaseError as exc:
                code = getattr(exc.__cause__, "sqlstate", None)
                transient = (code in ("40001", "40P01", "55P03") or (code or "").startswith("08")
                             or (code is None and isinstance(exc, (InterfaceError, OperationalError))))
                return JsonResponse({"error": "unavailable" if transient else failure,
                                     "reference": str(uuid4())}, status=503 if transient else 500)
        return handle
    return decorate


def body(request, *fields):
    if request.content_type != "application/json" or len(request.body) > 4096:
        raise ValueError("invalid request body")
    data = json.loads(request.body.decode("utf-8"), object_pairs_hook=unique_fields)
    if not isinstance(data, dict) or set(data) != set(fields):
        raise ValueError("unexpected fields")
    return data


def identifier(value):
    if not isinstance(value, str):
        raise ValueError("invalid identifier")
    return str(UUID(value))


def positive_int(value):
    if type(value) is not int or not 0 < value <= shopping.MAX_QUANTITY:
        raise ValueError("invalid integer")
    return value


@api("POST", failure="checkout_failed")
def checkout(request, actor, clock):
    key = request.headers.get("Idempotency-Key", "")
    if "," in key or not re.fullmatch(r"[!-~]{1,128}", key):
        raise ValueError("bad header")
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
def catalogue(request, _actor, clock, offer_id=None, categories=False):
    allowed = {"siteId", "lang"}
    if not offer_id:
        allowed.update(("limit", "after"))
        if not categories:
            allowed.update(("q", "category"))
    params = query_fields(request, allowed)
    lang = params.get("lang", "en")
    limit = page_size(params)
    if lang not in ("en", "gu", "hi"):
        raise ValueError("invalid search")
    after = params.get("after")
    if after and not categories:
        after = identifier(after)
    return 200, shopping.catalogue(identifier(params.get("siteId")), clock(), lang=lang, limit=limit,
                                   query=params.get("q", ""), category=params.get("category", ""),
                                   after=after, offer=identifier(offer_id) if offer_id else None,
                                   categories=categories)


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
def quote(request, actor, clock):
    data = body(request, "cartId", "cartVersion", "delivery", "locality")
    locality = data["locality"]
    if data["delivery"] != "immediate" or not valid_text(locality) or not locality.strip():
        raise ValueError("invalid delivery request")
    return 201, shopping.issue_quote(actor, identifier(data["cartId"]), positive_int(data["cartVersion"]),
                                     locality, clock)


@api("GET")
def quote_detail(request, actor, clock, quote_id):
    return 200, shopping.get_quote(actor, identifier(quote_id))


urlpatterns = [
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
]
