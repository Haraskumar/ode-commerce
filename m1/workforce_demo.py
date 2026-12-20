"""Disposable local owner console, plus a separately credentialed loopback HTTPS process."""
from contextlib import contextmanager, ExitStack
from datetime import timedelta
import ssl
from getpass import GetPassWarning, getpass
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import warnings
from threading import Thread
from time import monotonic
from uuid import UUID
from wsgiref.simple_server import make_server

import django
django.setup()
from django.conf import settings
from django.core.wsgi import get_wsgi_application
from django.db import DatabaseError

from . import workforce_admin
from .browser_demo import DemoServer, QuietHandler, tls_context
from .checkout import Denied
from .fixture import NOW
from .web_config import CUSTOMER_AUTHORITY, CUSTOMER_PORT, ORIGIN, PORT


def serve(folder, customer_site=None):
    if ("provision" in settings.DATABASES or settings.M2_ALLOW_SYNTHETIC_STAFF or settings.M1_ALLOW_SYNTHETIC_ACTOR
            or "ODE_M1_FIXTURE_PASSWORD" in os.environ or not settings.ODE_DISPOSABLE):
        raise SystemExit("Unsafe listener configuration")
    if customer_site:
        from .web import LoopbackBoundary
        if not settings.ODE_BROWSER_DEMO or settings.WORKFORCE_WEB or settings.WORKFORCE_KEYS:
            raise SystemExit("Unsafe customer listener configuration")
        settings.ALLOWED_HOSTS = ["localhost"]
        settings.ODE_DEMO_SITE = customer_site
        LoopbackBoundary.authority = CUSTOMER_AUTHORITY
        LoopbackBoundary.origin = "https://" + CUSTOMER_AUTHORITY
    elif not settings.WORKFORCE_WEB or settings.ODE_BROWSER_DEMO:
        raise SystemExit("Unsafe workforce listener configuration")
    application = get_wsgi_application()
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(Path(folder)/"demo.pem",Path(folder)/"demo.key")
    started = float(os.environ["ODE_DEMO_STARTED"])

    def handle(environ,start_response):
        environ["wsgi.url_scheme"] = "https"
        # Only the synthetic order fixtures use this business clock. Authentication uses real time.
        environ["ode.clock"] = lambda: NOW+timedelta(seconds=monotonic()-started)
        return application(environ,start_response)

    with make_server("127.0.0.1",CUSTOMER_PORT if customer_site else PORT,handle,
                     server_class=DemoServer,handler_class=QuietHandler) as server:
        server.socket = context.wrap_socket(server.socket,server_side=True)
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            print("ready",flush=True)
            sys.stdin.readline()
        finally:
            server.shutdown()
            thread.join()


def console():
    if not sys.stdin.isatty():
        raise SystemExit("Interactive terminal required")
    warnings.simplefilter("error",GetPassWarning)  # Never fall back to echoed credentials.
    print("Local fictional accounts only. Use a fresh 43+ character random URL-safe invitation from a password manager.")
    print("bootstrap LOGIN | create LOGIN | reinvite LOGIN | suspend LOGIN | grant/revoke LOGIN ROLE SCOPE_UUID | quit")
    print("hold-factor LOGIN | hold-password LOGIN | status LOGIN (no recovery release)")
    while True:
        command = input("workforce> ").split()
        if command==["quit"]:
            return
        try:
            action,login,*args = command
            if action not in workforce_admin.COMMANDS or len(args)!=(2 if action in ("grant","revoke") else 0):
                raise ValueError
            invitation = getpass("New single-use invitation: ") if action in ("bootstrap","create","reinvite") else None
            if action=="bootstrap":
                principal = workforce_admin.bootstrap(login,invitation)
            else:
                principal = workforce_admin.manage(input("Owner login: "),getpass("Owner password: "),
                    getpass("Fresh owner factor code: "),action,login,invitation=invitation,
                    role=args[0] if args else None,scope=UUID(args[1]) if args else None)
            print(principal if action=="status" else f"Recorded {action} for principal {principal}")
        except (ValueError,Denied,DatabaseError):
            print("Command denied or invalid. Check authority, credentials, scope and current state.")


@contextmanager
def listener(folder,env,*args):
    with subprocess.Popen([sys.executable,"-m","m1.workforce_demo","serve",folder,*args],
                          stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True,env=env) as worker:
        try:
            if worker.stdout.readline().strip()!="ready":
                raise RuntimeError("Local listener did not start")
            yield
        finally:
            worker.stdin.close()
            worker.wait(timeout=10)
        if worker.returncode:
            raise RuntimeError("Local listener failed")


def main(action):
    workforce_admin.require_console()
    from .partner_fixture import PartnerJourney
    from .vendor_fixture import Shop
    journey = PartnerJourney()
    other = Shop(sku=journey.shop.sku,label="Fixture shop B",price=11000)
    from .fixture import fixture_db
    with fixture_db() as db:
        db.execute("INSERT INTO partner_site VALUES (%s,%s,true,12,4)",(journey.site.site,other.seller))
        db.execute("INSERT INTO partner_verified_stock VALUES (%s,1)",(other.offer,))
    server_env = {k:v for k,v in os.environ.items() if k not in (
        "ODE_WORKFORCE_ADMIN_PASSWORD","ODE_WORKFORCE_CUSTOMER_PASSWORD","ODE_M1_FIXTURE_PASSWORD",
        "ODE_BROWSER_MODE","ODE_DISPLAY_TEST_CODE")}
    server_env.update(ODE_WORKFORCE_MODE="loopback_tls",ODE_M2_STAFF="disabled",ODE_DEMO_STARTED=str(monotonic()))
    with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/".tmp") as folder, ExitStack() as servers:
        _,pin = tls_context(Path(folder))
        servers.enter_context(listener(folder,server_env))
        if action=="workforce-smoke":
            from .workforce_smoke import run
            run(journey,other,Path(folder)/"demo.pem")
            return
        customer_env = {k:v for k,v in server_env.items() if not k.startswith("ODE_WORKFORCE_")}
        customer_env.update(ODE_M1_ROLE="ode_checkout",ODE_M1_PASSWORD=os.environ["ODE_WORKFORCE_CUSTOMER_PASSWORD"],
                            ODE_BROWSER_MODE="loopback_tls",ODE_DISPLAY_TEST_CODE="fictional_only")
        servers.enter_context(listener(folder,customer_env,str(journey.site.site)))
        if action=="operator-smoke":
            from .operator_smoke import run
            run(journey,other,folder,pin)
        else:
            print("Workforce:",ORIGIN," Customer: https://" + CUSTOMER_AUTHORITY + "/")
            print("Site",journey.site.site,"zone",journey.site.zone,"sellers",journey.shop.seller,other.seller)
            console()


if __name__=="__main__":
    if sys.argv[1]=="serve":
        serve(*sys.argv[2:])
    else:
        main(sys.argv[1])
