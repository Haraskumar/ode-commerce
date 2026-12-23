"""No external probes. Never interpolate exception, request or credential contents."""
import json
import logging
from uuid import uuid4

from django.conf import settings
from django.db import DatabaseError, connection, transaction
from django.http import JsonResponse
from django.views.decorators.http import require_GET

from . import identity

log = logging.getLogger("ode.health")


def begin(request):
    request.ode_reference = str(uuid4())


def finish(request, response):
    response["X-Request-ID"] = request.ode_reference
    if response.status_code >= 500:
        category = getattr(request, "ode_category", "application")
        log.error(json.dumps({"request":request.ode_reference,"status":response.status_code,
                              "category":category,"portal":"staff" if settings.WORKFORCE_WEB else "customer"}))


@require_GET
def live(request):
    return JsonResponse({"ok":True})


def dependencies():
    if getattr(settings, "ODE_PRIVATE", False):
        from .private import check_site
        check_site()
        if not settings.WORKFORCE_WEB:
            raise ValueError("customer authentication disabled")
        return
    if settings.ODE_BROWSER_DEMO:
        if not identity.local_enabled():
            raise ValueError("customer authentication disabled")
    elif not settings.WORKFORCE_WEB or not settings.WORKFORCE_KEYS:
        raise ValueError("workforce authentication disabled")
    with transaction.atomic(), connection.cursor() as cur:
        cur.execute("SET LOCAL statement_timeout='1000ms'")
        cur.execute("SELECT site_id,paused FROM intake_state LIMIT 1")
        if getattr(settings,"ODE_REHEARSAL",False):
            from .rehearsal import check_database
            check_database(cur,settings.ODE_SHIFT_INSTANCE,settings.ODE_DEMO_SITE,connection.settings_dict["USER"])
            cur.execute("SELECT order_id FROM shortage_hold LIMIT 0")
            if not settings.DELIVERY_SECRET or settings.ODE_DISPLAY_TEST_CODE:
                raise ValueError("invalid proof configuration")


@require_GET
def ready(request):
    try:
        dependencies()
    except DatabaseError:
        request.ode_category = "database_unavailable_or_schema"
    except (ValueError,KeyError,AttributeError):
        request.ode_category = "configuration_or_grants"
    else:
        return JsonResponse({"ok":True})
    return JsonResponse({"ok":False},status=503)
