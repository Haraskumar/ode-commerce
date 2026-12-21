"""Explicit loopback synthetic WSGI entry point. Never accepts a database URL."""
from datetime import timedelta
import json
import os
from pathlib import Path
import re
import ssl
import sys
from threading import Thread
from uuid import UUID
from wsgiref.simple_server import make_server

import django
from django.conf import settings
from django.core.wsgi import get_wsgi_application
from django.db import connection
from django.utils import timezone

from . import address_crypto
from .rehearsal import DB, ROLES, check_database


def secret(name):
    value = os.environ["ODE_SHIFT_"+name]
    if not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("invalid rehearsal secret")
    return value


def application_factory():
    env = os.environ
    role = env["ODE_M1_ROLE"]
    customer = role=="ode_checkout"
    if (env.get("ODE_M1_SYNTHETIC")!="rehearsal" or role not in ROLES[:2]
            or any(k.startswith(("PG","DJANGO_","ODE_WORKFORCE_","ODE_BROWSER_")) for k in env)
            or any(k in env for k in ("ODE_M1_FIXTURE_PASSWORD","ODE_M2_STAFF","ODE_DISPLAY_TEST_CODE",
                                      "ODE_SHIFT_FACTOR" if customer else "ODE_SHIFT_LOGIN"))):
        raise ValueError("unsafe rehearsal environment")
    from . import settings as defaults
    from .web_config import CUSTOMER_AUTHORITY, CUSTOMER_PORT, PORT, WEB_SETTINGS, WORKFORCE_SETTINGS
    ports = (PORT, CUSTOMER_PORT, int(env["ODE_M1_PORT"]))
    if len(set(ports))!=3 or any(not 1024<=p<=65535 or p in (8765,8766) for p in ports):
        raise ValueError("unsafe rehearsal ports")
    profile, kid, keys = address_crypto.config(env)
    if profile!="synthetic":
        raise ValueError("wrong address profile")
    address_crypto.cipher_for(keys, kid, bytes(12), b"configuration check")
    site, instance = UUID(env["ODE_SHIFT_SITE"]), UUID(env["ODE_SHIFT_INSTANCE"])
    options = {k:v for k,v in vars(defaults).items() if k.isupper()}
    options.update(WEB_SETTINGS if customer else WORKFORCE_SETTINGS)
    options.update(SECRET_KEY=secret("DJANGO"), ODE_REHEARSAL=True, ODE_BROWSER_DEMO=customer,
                   ODE_DEMO_SITE=site, ODE_SHIFT_INSTANCE=instance, DELIVERY_SECRET=secret("DELIVERY"),
                   ALLOWED_HOSTS=["localhost" if customer else "127.0.0.1"])
    if customer:
        from .identity import HarnessDelivery
        if not env.get("ODE_SHIFT_PIPE"):
            raise ValueError("no private test channel")
        options.update(CUSTOMER_AUTH_MODE="rehearsal_pipe", LOCAL_LOGIN_KEY=secret("LOGIN"),
                       LOGIN_DELIVERY=HarnessDelivery())
    else:
        options.update(WORKFORCE_ACTIVE="local", WORKFORCE_KEYS=json.dumps({"local":secret("FACTOR")}))
    options["DATABASES"]["default"]["NAME"] = DB
    settings.configure(**options)
    django.setup()
    with connection.cursor() as cur:
        check_database(cur, instance, site, role)
    if customer:
        from .web import LoopbackBoundary
        LoopbackBoundary.authority = CUSTOMER_AUTHORITY
        LoopbackBoundary.origin = "https://"+CUSTOMER_AUTHORITY
    app = get_wsgi_application()
    offset = timedelta(seconds=int(env["ODE_SHIFT_OFFSET"]))

    def application(environ, start_response):
        environ["ode.clock"] = lambda: timezone.now()+offset
        return app(environ, start_response)

    return application


def serve(folder):
    app = application_factory()
    from .browser_demo import DemoServer, QuietHandler
    from .web_config import CUSTOMER_PORT, PORT
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.minimum_version = ssl.TLSVersion.TLSv1_2
    tls.load_cert_chain(folder/"demo.pem", folder/"demo.key")
    port = CUSTOMER_PORT if settings.ODE_BROWSER_DEMO else PORT

    def https(environ, start_response):
        environ["wsgi.url_scheme"] = "https"
        return app(environ, start_response)

    with make_server("127.0.0.1", port, https, server_class=DemoServer, handler_class=QuietHandler) as server:
        server.socket = tls.wrap_socket(server.socket, server_side=True)
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            print("ready", flush=True)
            if settings.ODE_BROWSER_DEMO:
                from multiprocessing.connection import PipeConnection
                with PipeConnection(int(os.environ.pop("ODE_SHIFT_PIPE")), readable=False) as sender:
                    for line in sys.stdin:
                        if re.fullmatch("[0-9]{2}", line.strip()):
                            message = settings.LOGIN_DELIVERY.take("+120255501"+line.strip())
                            sender.send_bytes(json.dumps(message).encode())
            else:
                sys.stdin.readline()
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    try:
        serve(Path(sys.argv[1]))
    except Exception as exc:
        raise SystemExit(f"Listener refused startup: {type(exc).__name__}") from None
