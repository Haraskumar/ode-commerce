"""Disposable single-request test process. No listener or fault switch in deployed code."""
import json
import os
import sys

from django.db import connection
from django.test import Client

from .rehearsal_wsgi import application_factory
from .web_config import AUTHORITY


def main():
    if os.environ.get("ODE_M1_ROLE") != "ode_operator":
        raise ValueError("staff drill only")
    application_factory()
    from datetime import timedelta
    from django.utils import timezone
    request = json.load(sys.stdin)
    stage = request["stage"]
    if stage not in ("before","after"):
        raise ValueError("unknown barrier")
    client = Client(enforce_csrf_checks=True, HTTP_HOST=AUTHORITY, REMOTE_ADDR="127.0.0.1",
                    HTTP_ORIGIN="https://"+AUTHORITY)
    for name, value in request["cookies"].items():
        client.cookies[name] = value
    csrf = client.get("/v1/workforce/csrf",secure=True).json()["csrfToken"]
    original = connection.commit

    def barrier():
        # Intercept the outermost Django commit, not an inner savepoint. Verify
        # the uncommitted receipt in this exact PostgreSQL transaction first.
        with connection.connection.cursor() as cur:
            table = "shop_release" if request["path"].endswith("/collection") else "delivery_event"
            cur.execute(f"""SELECT version,current_setting('fsync'),current_setting('synchronous_commit')
                            FROM {table} WHERE command_key=%s""",(request["key"],))
            if cur.fetchall() != [(request["body"]["expectedVersion"]+1,"on","on")]:
                raise AssertionError("not at the requested durable write")
        if stage == "after":
            original()
        # Abrupt exit: no Python finally, rollback hook, response or graceful close.
        os._exit(71 if stage=="before" else 72)

    connection.commit = barrier
    offset = timedelta(seconds=int(os.environ["ODE_SHIFT_OFFSET"]))
    response = client.post(request["path"],request["body"],content_type="application/json",secure=True,
                           HTTP_X_CSRFTOKEN=csrf,HTTP_IDEMPOTENCY_KEY=request["key"],
                           **{"ode.clock":lambda: timezone.now()+offset})
    raise AssertionError(f"commit barrier not reached: HTTP {response.status_code}")


if __name__ == "__main__":
    main()
