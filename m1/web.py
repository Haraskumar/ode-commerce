"""Loopback HTTPS transport around the existing customer commands; no new auth authority."""
import base64
import hashlib
from pathlib import Path

from django.conf import settings
from django.core.exceptions import DisallowedHost
from django.http import HttpResponse, JsonResponse
from django.middleware.csrf import get_token, rotate_token
from django.urls import path
from django.utils.cache import patch_vary_headers
from django.views.decorators.http import require_GET

from . import health, identity, urls
from .web_config import AUTHORITY, COOKIE, ORIGIN

ASSETS = Path(__file__).with_name("web_assets")


def csrf_failure(request, reason=""):
    return JsonResponse({"error": "csrf_denied"}, status=403)


class LoopbackBoundary:
    authority = AUTHORITY
    origin = ORIGIN
    def __init__(self, get_response):
        self.get_response = get_response
        if getattr(settings, "ODE_PRIVATE", False):
            self.origin = settings.ODE_ORIGIN
            self.authority = self.origin.removeprefix("https://")

    def enabled(self):
        return not settings.WORKFORCE_WEB and (
            getattr(settings, "ODE_PRIVATE", False) or (settings.ODE_BROWSER_DEMO and identity.local_enabled()))

    def __call__(self, request):
        health.begin(request)
        try:
            permitted = (self.enabled()
                         and not settings.M1_ALLOW_SYNTHETIC_ACTOR and request.is_secure()
                         and request.get_host() == self.authority and request.META.get("REMOTE_ADDR") == "127.0.0.1")
        except DisallowedHost:
            permitted = False
        if not permitted:
            response = JsonResponse({"error": "not_found"}, status=404)
        elif request.headers.get("Origin", self.origin) != self.origin:
            response = JsonResponse({"error": "origin_denied"}, status=403)
        else:
            response = self.get_response(request)
        response["Cache-Control"] = "no-store"
        response["X-Content-Type-Options"] = "nosniff"
        response["X-Frame-Options"] = "DENY"
        response["Referrer-Policy"] = "same-origin"
        response["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'; "
            "base-uri 'none'; form-action 'none'"
        )
        if hasattr(response, "stylesheet_digest"):
            response["Content-Security-Policy"] += f"; style-src 'sha256-{response.stylesheet_digest}'"
        health.finish(request, response)
        patch_vary_headers(response, ["Cookie"])
        return response


class CustomerCookie:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Never select a user from another authentication scheme on this listener.
        if ("Authorization" in request.headers or "ode.synthetic_actor" in request.META
                or "ode.staff_actor" in request.META or "ode.local_session" in request.META):
            return JsonResponse({"error": "unsupported_auth"}, status=401)
        token = request.COOKIES.get(COOKIE)
        initial = identity.SessionGrant(token) if token else None
        channel = urls.LocalSessionChannel(initial)
        request.META["ode.local_session"] = channel
        request.META["ode.demo_browser"] = True
        response = self.get_response(request)
        if response.status_code == 200 and channel.grant is not initial:
            rotate_token(request)
            grant = channel.grant
            response.set_cookie(COOKIE, grant.token if grant else "",
                                max_age=settings.LOGIN_SESSION_SECONDS if grant else 0,
                                path="/", secure=True, httponly=True, samesite="Lax")
        return response


@require_GET
def bootstrap(request):
    # Masked CSRF token only. The CSRF secret and session cookie are HttpOnly.
    return JsonResponse({"csrfToken": get_token(request)})


@require_GET
def page(request):
    if getattr(settings, "ODE_PRIVATE", False):
        return HttpResponse("Customer verification unavailable.", status=503, content_type="text/plain")
    # Authorize only the exact static CSS in this document. No user data or inline scripts.
    css = "\n".join((ASSETS / name).read_text(encoding="utf8") for name in ("ui.css", "customer.css"))
    html = (ASSETS / "index.html").read_text(encoding="utf8").replace("/* bundled styles */", css)
    if getattr(settings, "ODE_REHEARSAL", False):
        html = html.replace('class="note good row"', 'class="note good row" hidden').replace(
            'data-t="code"', 'data-t="harnessCode"')
    response = HttpResponse(html, content_type="text/html; charset=utf-8")
    response.stylesheet_digest = base64.b64encode(hashlib.sha256(css.encode()).digest()).decode("ascii")
    return response


@require_GET
def script(request, name):
    return HttpResponse((ASSETS / name).read_bytes(), content_type="text/javascript; charset=utf-8")


@require_GET
def demo_site(request):
    site = getattr(settings, "ODE_DEMO_SITE", None)
    if not site:
        return JsonResponse({"error": "not_found"}, status=404)
    return JsonResponse({"siteId": site})


health_patterns = [path("live", health.live), path("ready", health.ready)]

urlpatterns = [
    *health_patterns,
    path("", page),
    path("ui.js", script, {"name": "ui.js"}),
    path("customer-words.js", script, {"name": "customer-words.js"}),
    path("demo.js", script, {"name": "demo.js"}),
    path("demo/site", demo_site),
    path("v1/auth/csrf", bootstrap),
    *urls.urlpatterns,
]
