"""Only the dedicated, disposable TLS listener exposes workforce authentication."""
from django.conf import settings
from django.core.exceptions import RequestDataTooBig
from django.db import connection, transaction
from django.http import HttpResponse, JsonResponse
from django.middleware.csrf import rotate_token
from django.urls import path
from django.views.decorators.debug import sensitive_variables

from . import delivery, identity, packing, urls, workforce
from .checkout import first, rows
from .web import ASSETS, LoopbackBoundary, bootstrap, health_patterns
from .web_config import ORIGIN, WORKFORCE_COOKIE


class WorkforceBoundary(LoopbackBoundary):
    def enabled(self):
        return (settings.WORKFORCE_WEB and not settings.ODE_BROWSER_DEMO and (identity.local_enabled() or getattr(settings, "ODE_REHEARSAL", False)
                or getattr(settings, "ODE_PRIVATE", False))
                and not settings.M2_ALLOW_SYNTHETIC_STAFF)

    def __call__(self, request):
        response = super().__call__(request)
        response["Content-Security-Policy"] += "; style-src 'self'"
        if not response.streaming:
            response.setdefault("Content-Length",str(len(response.content)))
        return response


class WorkforceCookie:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Read bounded JSON before a revoked session can short-circuit the view.
        # Closing the loopback TLS socket with unread POST data can reset a 401.
        if request.method in ("POST","PUT"):
            try:
                if len(request.body)>settings.DATA_UPLOAD_MAX_MEMORY_SIZE:
                    raise RequestDataTooBig
            except RequestDataTooBig:
                return JsonResponse({"error":"invalid_request"},status=400)
        if ("Authorization" in request.headers or any(k in request.META for k in
                ("ode.synthetic_actor","ode.staff_actor","ode.local_session"))):
            return JsonResponse({"error":"unsupported_auth"},status=401)
        if request.method not in ("GET","HEAD") and request.headers.get("Origin")!=getattr(settings, "ODE_ORIGIN", ORIGIN):
            return JsonResponse({"error":"origin_denied"},status=403)
        request.workforce_token = request.COOKIES.get(WORKFORCE_COOKIE,"")
        response = self.get_response(request)
        if response.status_code==200 and hasattr(request,"next_workforce_token"):
            rotate_token(request)
            token = request.next_workforce_token
            response.set_cookie(WORKFORCE_COOKIE,token,path="/",secure=True,httponly=True,
                                samesite="Strict",max_age=None if token else 0)
        return response


FIELDS = {
    "activate": ("login","invitation","password"),
    "confirm": ("code",),
    "login": ("login","password","code"),
    "logout": (),
    "logout-all": (),
    "change-password": ("password","code","newPassword"),
    "replace-factor": ("password","code"),
    "confirm-replacement": ("code",),
    "migrate-factor": ("login","password"),
    "confirm-migration": ("password","legacyCode","code"),
}


@urls.api("POST",private=False)
@sensitive_variables()
def authenticate(request, _actor, _clock, operation):
    data = urls.body(request,*FIELDS[operation])
    token = request.workforce_token
    if "login" in data:
        data["login"] = workforce.login_name(data["login"])
        subject = data["login"]
    else:
        with connection.cursor() as cur:
            parent = first(cur,"""SELECT a.login FROM workforce_account a JOIN workforce_session s USING(principal_id)
                                  WHERE s.digest=%s AND s.revoked_at IS NULL AND s.expires_at>clock_timestamp()
                                  AND s.seen_at>clock_timestamp()-%s*interval '1 second'""",
                           (workforce.digest(token),settings.WORKFORCE_IDLE))
        subject = parent["login"] if parent else None
    if operation not in ("logout","logout-all"):
        workforce.throttle(request.META.get("REMOTE_ADDR"),subject)
    with transaction.atomic(), connection.cursor() as cur:
        result, replacement = workforce.authenticate(cur,operation,data,token)
    if replacement is not None:
        request.next_workforce_token = replacement
    return 200,result


@urls.api("GET",staff=True)
def session(request, actor, _clock):
    with connection.cursor() as cur:
        roles = first(cur,"""SELECT EXISTS(SELECT FROM m4_vendor_scope(%s)) AS vendor,
            EXISTS(SELECT FROM m2_live_grants(%s,'manager')) AS manager,
            EXISTS(SELECT FROM m2_live_grants(%s,'rider')) AS rider""",(actor,actor,actor))
    return 200,{"authenticated":True,"principalId":actor,"roles":[k for k,v in roles.items() if v],
                "idleSeconds":settings.WORKFORCE_IDLE}


@urls.api("GET",staff=True,query=True)
def board(request,actor,clock):
    params = urls.query_fields(request,{"after"})
    after = urls.identifier(params["after"]) if "after" in params else None
    with connection.cursor() as cur:
        scope,values = packing.visibility(cur,actor,"manager")
        page = rows(cur,"""SELECT p.id AS "orderId",p.state,p.fulfilment_version AS version,
            d.phase AS task,d.rider_id AS "riderId",q.site_id AS "siteId",g.issuer_label AS seller,
            CASE WHEN hold.order_id IS NOT NULL THEN 'stock_shortage'
                WHEN p.state='received' AND r.order_id IS NOT NULL
                THEN coalesce(v.outcome,CASE WHEN r.respond_by<=%s THEN 'late' ELSE 'pending' END)
                WHEN p.state='confirmed' AND r.order_id IS NOT NULL THEN 'accepted'
                ELSE p.state END AS progress, v.ready_at AS "readyEstimate", r.respond_by AS "respondBy",
            v.hold_detail AS "holdDetail", seen.seen_at AS "riderSeenAt",
            (hold.order_id IS NULL AND origin.order_id IS NOT NULL AND NOT (h.order_id IS NOT NULL AND d.holder_id IS NULL)) AS assignable
            FROM purchase p JOIN quote q ON q.id=p.quote_id JOIN seller_group g ON g.order_id=p.id
            LEFT JOIN partner_request r ON r.order_id=p.id LEFT JOIN partner_decision v ON v.order_id=p.id
            LEFT JOIN shortage_hold hold ON hold.order_id=p.id
            LEFT JOIN m4_dispatch_origin origin ON origin.order_id=p.id
            LEFT JOIN delivery_task d ON d.order_id=p.id
            LEFT JOIN m4_current_assignment a ON a.order_id=p.id
            LEFT JOIN assignment_seen seen ON seen.order_id=p.id AND seen.assignment_version=a.version
            LEFT JOIN shop_release h ON h.order_id=p.id AND h.assignment_version=a.version
            WHERE p.state NOT IN ('cancelled','delivered')""" + scope +
            " AND (%s::uuid IS NULL OR p.id>%s) ORDER BY p.id LIMIT 51",(clock(),*values,after,after))
        sites = list({o["siteId"] for o in page[:50] if o["assignable"]})
        riders = rows(cur,"""SELECT DISTINCT g.site_id,g.principal_id FROM staff_grant g
            JOIN workforce_account w USING(principal_id) JOIN principal p ON p.id=w.principal_id
            WHERE g.site_id=ANY(%s::uuid[]) AND g.role='rider' AND g.ended_at IS NULL
              AND p.enabled AND NOT w.suspended AND w.factor IS NOT NULL ORDER BY g.site_id,g.principal_id""",(sites,))
        for order in page[:50]:
            order["riders"] = [r["principal_id"] for r in riders if order["assignable"]
                and r["site_id"]==order["siteId"] and r["principal_id"]!=order["riderId"]]
        return 200,{"orders":page[:50],"next":page[49]["orderId"] if len(page)>50 else None}


@urls.api("GET",staff=True)
def task_detail(request,actor,clock,order_id):
    order = urls.identifier(order_id)
    result = delivery.detail(actor,"rider",order)
    if result["task"] == "assigned":
        # The outer workforce transaction still holds the purchase read lock.
        with connection.cursor() as cur:
            result.update(delivery.assignment_status(cur, order, actor) or {})
    # Bind proof to the viewed generation. Never project its nonce, verifier or code.
    if result["task"]=="in_transit":
        with connection.cursor() as cur:
            result.update(first(cur,"""SELECT proof_id AS "proofId" FROM delivery_task WHERE order_id=%s
                AND rider_id=%s AND holder_id=%s AND phase='in_transit'""",(order,actor,actor)) or {})
    return 200,result


def asset(request,name,kind):
    if request.method!="GET":
        return JsonResponse({"error":"method_not_allowed"},status=405)
    return HttpResponse((ASSETS/name).read_bytes(),content_type=kind+"; charset=utf-8")


urlpatterns = [
    *health_patterns,
    path("",asset,{"name":"workforce.html","kind":"text/html"}),
    path("ui.css",asset,{"name":"ui.css","kind":"text/css"}),
    path("ui.js",asset,{"name":"ui.js","kind":"text/javascript"}),
    path("workforce.css",asset,{"name":"workforce.css","kind":"text/css"}),
    path("workforce.js",asset,{"name":"workforce.js","kind":"text/javascript"}),
    path("languages.js",asset,{"name":"languages.js","kind":"text/javascript"}),
    path("v1/workforce/board",board),
    path("v1/workforce/tasks/<str:order_id>",task_detail),
    path("v1/workforce/csrf",bootstrap),
    path("v1/workforce/session",session),
    *[path("v1/workforce/"+op,authenticate,{"operation":op}) for op in FIELDS],
    *urls.operator_patterns,
]
