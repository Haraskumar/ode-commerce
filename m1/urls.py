from dataclasses import dataclass
import json
import re
from uuid import UUID, uuid4

from django.conf import settings
from django.core.exceptions import RequestDataTooBig
from django.db import DatabaseError
from django.http import JsonResponse
from django.urls import path
from django.utils import timezone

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


def checkout(request):
    # This object can only be installed by the in-process harness. WSGI HTTP headers
    # are strings under HTTP_* keys. No login-as-user header or public test route.
    actor = request.META.get("ode.synthetic_actor")
    if not getattr(settings, "M1_ALLOW_SYNTHETIC_ACTOR", False) or not isinstance(actor, SyntheticActor):
        return JsonResponse({"error": "unauthenticated"}, status=401)
    if request.method != "POST":
        return JsonResponse({"error": "method_not_allowed"}, status=405)
    try:
        key = request.headers.get("Idempotency-Key", "")
        # A comma can represent multiple header values coalesced by a gateway.
        if request.content_type != "application/json" or "," in key or not re.fullmatch(r"[!-~]{1,128}", key):
            raise ValueError("bad header")
        if len(request.body) > 4096:
            raise ValueError("large body")
        data = json.loads(request.body.decode("utf-8"), object_pairs_hook=unique_fields)
        if (not isinstance(data, dict) or set(data) != {"quoteId", "cartVersion", "method"}
                or data["method"] != "cod" or type(data["cartVersion"]) is not int
                or not 0 < data["cartVersion"] <= 2147483647 or not isinstance(data["quoteId"], str)):
            raise ValueError("bad shape")
        data["quoteId"] = str(UUID(data["quoteId"]))
        status, body = submit(actor.principal_id, key, data, request.META.get("ode.clock", timezone.now))
        return JsonResponse(body, status=status)
    except (ValueError, RecursionError, RequestDataTooBig):
        return JsonResponse({"error": "invalid_request"}, status=400)
    except Denied as exc:
        return JsonResponse(exc.body, status=exc.status)
    except DatabaseError as exc:
        # Atomic block has exited: do not expose SQL, parameter values or a stale order reference.
        code = getattr(exc.__cause__, "sqlstate", None)
        transient = code in (None, "40001", "40P01", "55P03") or code.startswith("08")
        return JsonResponse({"error": "unavailable" if transient else "checkout_failed",
                             "reference": str(uuid4())}, status=503 if transient else 500)


urlpatterns = [path("v1/orders", checkout)]
