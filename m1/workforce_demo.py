"""Disposable local owner console, plus a separately credentialed loopback HTTPS process."""
from getpass import GetPassWarning, getpass
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import warnings
from threading import Thread
from uuid import UUID
from wsgiref.simple_server import make_server

import django
django.setup()
from django.conf import settings
from django.core.wsgi import get_wsgi_application
from django.db import DatabaseError

from . import workforce_admin
from .browser_demo import QuietHandler, tls_context
from .checkout import Denied
from .fixture import NOW
from .web_config import ORIGIN


def serve(folder):
    if (not settings.WORKFORCE_WEB or "provision" in settings.DATABASES or settings.M2_ALLOW_SYNTHETIC_STAFF
            or settings.M1_ALLOW_SYNTHETIC_ACTOR or settings.ODE_BROWSER_DEMO
            or "ODE_M1_FIXTURE_PASSWORD" in os.environ):
        raise SystemExit("Unsafe workforce listener configuration")
    application = get_wsgi_application()
    context,_ = tls_context(Path(folder))

    def handle(environ,start_response):
        environ["wsgi.url_scheme"] = "https"
        # Only the synthetic order fixtures use this business clock. Authentication uses real time.
        environ["ode.clock"] = lambda: NOW
        return application(environ,start_response)

    with make_server("127.0.0.1",8765,handle,handler_class=QuietHandler) as server:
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
    while True:
        command = input("workforce> ").split()
        if command==["quit"]:
            return
        try:
            action,login,*args = command
            if action not in workforce_admin.REASONS or len(args)!=(2 if action in ("grant","revoke") else 0):
                raise ValueError
            invitation = getpass("New single-use invitation: ") if action in ("bootstrap","create","reinvite") else None
            if action=="bootstrap":
                principal = workforce_admin.bootstrap(login,invitation)
            else:
                principal = workforce_admin.manage(input("Owner login: "),getpass("Owner password: "),
                    getpass("Fresh owner factor code: "),action,login,invitation=invitation,
                    role=args[0] if args else None,scope=UUID(args[1]) if args else None)
            print("Recorded",action,"for principal",principal)
        except (ValueError,Denied,DatabaseError):
            print("Command denied or invalid. Check authority, credentials, scope and current state.")


def main(action):
    workforce_admin.require_console()
    from .partner_fixture import PartnerJourney
    from .vendor_fixture import Shop
    journey = PartnerJourney()
    other = Shop(sku=journey.shop.sku,label="Fixture shop B")
    from .fixture import fixture_db
    with fixture_db() as db:
        db.execute("INSERT INTO partner_site VALUES (%s,%s,true,12,4)",(journey.site.site,other.seller))
        db.execute("INSERT INTO partner_verified_stock VALUES (%s,1)",(other.offer,))
    server_env = {k:v for k,v in os.environ.items()
                  if k not in ("ODE_WORKFORCE_ADMIN_PASSWORD","ODE_M1_FIXTURE_PASSWORD")}
    server_env.update(ODE_WORKFORCE_MODE="loopback_tls",ODE_M2_STAFF="disabled")
    with tempfile.TemporaryDirectory(dir=Path(__file__).resolve().parents[1]/".tmp") as folder:
        with subprocess.Popen([sys.executable,"-m","m1.workforce_demo","serve",folder],
                              stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True,env=server_env) as worker:
            try:
                fingerprint = worker.stdout.readline().strip()
                if not fingerprint.startswith("Disposable server certificate SHA-256:") or worker.stdout.readline().strip()!="ready":
                    raise RuntimeError("Workforce server did not start")
                if action=="workforce-smoke":
                    from .workforce_smoke import run
                    run(journey,other,Path(folder)/"demo.pem")
                else:
                    print(ORIGIN, fingerprint)
                    print("Site",journey.site.site,"zone",journey.site.zone,"sellers",journey.shop.seller,other.seller)
                    console()
            finally:
                worker.stdin.close()
                worker.wait(timeout=10)
            if worker.returncode:
                raise RuntimeError("Workforce listener failed")


if __name__=="__main__":
    if sys.argv[1]=="serve":
        serve(sys.argv[2])
    else:
        main(sys.argv[1])
