"""Single-user local HTTPS demonstration, never a deployment server."""
import base64
from datetime import timedelta
import hashlib
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
from threading import Thread
from time import monotonic
from wsgiref.simple_server import WSGIRequestHandler, make_server

from django.conf import settings
from django.core.wsgi import get_wsgi_application
from django.db import connection

from .fixture import Basket, NOW
from .identity import local_enabled
from .web_config import ORIGIN


class QuietHandler(WSGIRequestHandler):
    def log_message(self, *_args):
        # Do not log raw paths, query strings, cookies, Referer or request bodies.
        pass


def tls_context(folder):
    openssl = shutil.which("openssl") or r"C:\Program Files\Git\usr\bin\openssl.exe"
    key, cert = folder / "demo.key", folder / "demo.pem"
    subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
                    "-keyout", key, "-out", cert], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert, key)
    public = subprocess.check_output([openssl, "x509", "-in", cert, "-pubkey", "-noout"])
    der = subprocess.check_output([openssl, "pkey", "-pubin", "-outform", "DER"], input=public)
    fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text(encoding="ascii"))).hexdigest()
    print("Disposable server certificate SHA-256:", fingerprint, flush=True)
    return context, base64.b64encode(hashlib.sha256(der).digest()).decode("ascii")


def main():
    if not settings.ODE_BROWSER_DEMO or not local_enabled() or settings.M1_ALLOW_SYNTHETIC_ACTOR:
        raise SystemExit("This server requires the disposable browser runner.")
    basket = Basket(stock=5, prepare_cart=False)
    settings.ODE_DEMO_SITE = str(basket.site)
    del os.environ["ODE_M1_FIXTURE_PASSWORD"]  # seed capability is unnecessary while serving
    app = get_wsgi_application()
    started = monotonic()

    def wrapped(environ, start_response):
        environ["wsgi.url_scheme"] = "https"
        environ["ode.clock"] = lambda: NOW + timedelta(seconds=monotonic()-started)
        return app(environ, start_response)

    with tempfile.TemporaryDirectory(dir=".tmp") as tmp:
        context, pin = tls_context(Path(tmp))
        with make_server("127.0.0.1", 8765, wrapped, handler_class=QuietHandler) as server:
            server.socket = context.wrap_socket(server.socket, server_side=True)
            print(f"Fictional OTP browser demo: {ORIGIN}/ (Ctrl+C to stop)", flush=True)
            if "--smoke" not in sys.argv:
                try:
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass
                return
            thread = Thread(target=server.serve_forever)
            thread.start()
            try:
                # Browser process receives no database credentials or login key.
                safe_env = {k:v for k,v in os.environ.items() if not k.upper().startswith(("ODE_", "PG"))}
                subprocess.run(["node", "scripts/browser-smoke.mjs", tmp, pin], env=safe_env, check=True, timeout=90)
                with connection.cursor() as cur:
                    cur.execute("""SELECT (SELECT count(*) FROM purchase WHERE slot_id=s.id),
                        (SELECT sum(held) FROM lot WHERE site_id=%s), s.booked,
                        (SELECT count(*) FROM reservation r JOIN lot l ON l.id=r.lot_id WHERE l.site_id=%s)
                        FROM slot s WHERE s.id=%s""", (basket.site, basket.site, basket.slot))
                    counts = cur.fetchone()
                print("Purchases, held units, slot bookings, reservations:", counts)
                if counts != (1,1,1,1):
                    raise RuntimeError("Unexpected checkout effects")
            finally:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    main()
