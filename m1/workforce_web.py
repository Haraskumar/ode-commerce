"""Only the dedicated, disposable TLS listener exposes workforce authentication."""
from django.conf import settings
from django.core.exceptions import RequestDataTooBig
from django.db import connection, transaction
from django.http import JsonResponse
from django.middleware.csrf import rotate_token
from django.urls import path
from django.views.decorators.debug import sensitive_variables

from . import identity, urls, workforce
from .checkout import first
from .web import LoopbackBoundary, bootstrap
from .web_config import ORIGIN, WORKFORCE_COOKIE


class WorkforceBoundary(LoopbackBoundary):
    def enabled(self):
        return (settings.WORKFORCE_WEB and not settings.ODE_BROWSER_DEMO and identity.local_enabled()
                and not settings.M2_ALLOW_SYNTHETIC_STAFF)

    def __call__(self, request):
        response = super().__call__(request)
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
        if request.method not in ("GET","HEAD") and request.headers.get("Origin")!=ORIGIN:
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
                                  WHERE s.digest=%s AND s.revoked_at IS NULL""",(workforce.digest(token),))
        subject = parent["login"] if parent else "no-session"
    if operation not in ("logout","logout-all"):
        workforce.throttle(request.META.get("REMOTE_ADDR"),subject)
    with transaction.atomic(), connection.cursor() as cur:
        result, replacement = workforce.authenticate(cur,operation,data,token)
    if replacement is not None:
        request.next_workforce_token = replacement
    return 200,result


@urls.api("GET",staff=True)
def session(request, actor, _clock):
    return 200,{"authenticated":True,"principalId":actor}


urlpatterns = [
    path("v1/workforce/csrf",bootstrap),
    path("v1/workforce/session",session),
    *[path("v1/workforce/"+op,authenticate,{"operation":op}) for op in FIELDS],
    *urls.operator_patterns,
]
