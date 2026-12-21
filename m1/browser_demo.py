"""Single-user local HTTPS demonstration, never a deployment server."""
import base64
from datetime import timedelta
import errno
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
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer, make_server

from django.conf import settings
from django.core.wsgi import get_wsgi_application
from django.db import connection
from psycopg.types.json import Jsonb

from .fixture import NOW, fixture_db, insert
from .partner_fixture import PartnerJourney
from .packing_fixture import staff
from .vendor_fixture import Shop
from .identity import local_enabled
from .web_config import ORIGIN, PORT


class DemoServer(WSGIServer):
    # Windows permits two listeners to bind the same address with SO_REUSEADDR.
    allow_reuse_address = False

    def use_tls(self, context):
        # Accept must not block on a handshake before QuietHandler can bound
        # the socket. Chrome may open a speculative connection and never use it.
        self.socket = context.wrap_socket(self.socket, server_side=True, do_handshake_on_connect=False)

    def server_bind(self):
        try:
            super().server_bind()
        except OSError as error:
            if error.errno==errno.EADDRINUSE or getattr(error,"winerror",None) in (10013,10048):
                raise OSError(f"Demo loopback port {self.server_address[1]} already in use or unavailable") from error
            raise


class QuietHandler(WSGIRequestHandler):
    timeout = 2  # Local idle socket I/O only; not an application or session deadline.

    def handle(self):
        try:
            super().handle()
        except (TimeoutError, ConnectionError, ssl.SSLError):
            # Abandoned preconnects are not requests. Don't log peer details.
            self.close_connection = True

    def log_message(self, *_args):
        # Do not log raw paths, query strings, cookies, Referer or request bodies.
        pass


def tls_context(folder):
    openssl = shutil.which("openssl") or r"C:\Program Files\Git\usr\bin\openssl.exe"
    key, cert = folder / "demo.key", folder / "demo.pem"
    subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1,DNS:localhost",
                    "-keyout", key, "-out", cert], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert, key)
    public = subprocess.check_output([openssl, "x509", "-in", cert, "-pubkey", "-noout"])
    der = subprocess.check_output([openssl, "pkey", "-pubin", "-outform", "DER"], input=public)
    fingerprint = hashlib.sha256(ssl.PEM_cert_to_DER_cert(cert.read_text(encoding="ascii"))).hexdigest()
    print("Disposable server certificate SHA-256:", fingerprint, flush=True)
    return context, base64.b64encode(hashlib.sha256(der).digest()).decode("ascii")


def seed_search_smoke(shop):
    """Same 1,004-offer partner catalogue size and aliases as the independent probe."""
    with fixture_db() as db:
        def product(label, names, aliases, price, pack="500 g"):
            pid = insert(db,"product",label=label,names=Jsonb(names),aliases=aliases)
            sku = insert(db,"sku",product_id=pid,pack=pack,requires_expiry=False)
            offer = insert(db,"offer",sku_id=sku,seller_id=shop.seller,unit_paise=price,eligible=True)
            db.execute("INSERT INTO partner_verified_stock VALUES (%s,5)",(offer,))
            db.execute("""INSERT INTO vendor_availability_event
                (offer_id,seller_id,version,quantity,grant_id,actor_id,command_key,reported_at)
                VALUES (%s,%s,1,5,%s,%s,%s,%s)""",(offer,shop.seller,shop.grant,shop.actor,str(offer),NOW))

        product("Soap",{"gu":"સાબુ","hi":"साबुन"},["sabun","nahvanu"],3500,"100 g")
        product("Basmati Rice",{"gu":"બાસમતી ચોખા","hi":"बासमती चावल"},[],4000,"1 kg")
        product("Toor Dal",{"gu":"તુવેર દાળ","hi":"अरहर दाल"},[],3000)
        for n in range(1,1001):
            product(f"Item {n}",{"gu":f"વસ્તુ {n}","hi":f"वस्तु {n}"},[f"alias-{n}",f"guj-{n}"],2500+n%50*100)


def main():
    if not settings.ODE_BROWSER_DEMO or not local_enabled() or settings.M1_ALLOW_SYNTHETIC_ACTOR:
        raise SystemExit("This server requires the disposable browser runner.")
    # Seed both sources before serving, without enabling network staff commands.
    journey = PartnerJourney()
    basket = journey.site
    shop = journey.shop
    with fixture_db() as db:
        db.execute("""INSERT INTO vendor_availability_event
            (offer_id,seller_id,version,quantity,grant_id,actor_id,command_key,reported_at)
            VALUES (%s,%s,1,1,%s,%s,'browser-seed',%s)""",(shop.offer,shop.seller,shop.grant,shop.actor,NOW))
    two_shops = "--two-shops" in sys.argv
    if "--smoke" in sys.argv and not two_shops:
        seed_search_smoke(shop)
    if two_shops:
        second = Shop(label="Fixture shop B",sku=shop.sku,price=11000)
        with fixture_db() as db:
            db.execute("INSERT INTO partner_site VALUES (%s,%s,true,12,4)",(basket.site,second.seller))
            db.execute("INSERT INTO partner_verified_stock VALUES (%s,1)",(second.offer,))
            db.execute("""INSERT INTO vendor_availability_event
                (offer_id,seller_id,version,quantity,grant_id,actor_id,command_key,reported_at)
                VALUES (%s,%s,1,1,%s,%s,'browser-seed',%s)""",(second.offer,second.seller,second.grant,second.actor,NOW))
        extras = {}
        with fixture_db() as db:
            for vendor,special,price in ((shop,"Fixture rice",4000),(second,"Fixture soap",6000)):
                product = insert(db,"product",label=special)
                sku = insert(db,"sku",product_id=product,pack="1 pack",requires_expiry=False)
                extra = insert(db,"offer",sku_id=sku,seller_id=vendor.seller,unit_paise=price,eligible=True)
                extras[vendor.actor] = extra
                db.execute("UPDATE partner_verified_stock SET units=2 WHERE offer_id=%s",(vendor.offer,))
                db.execute("INSERT INTO partner_verified_stock VALUES (%s,1)",(extra,))
                for offer,qty,version in ((vendor.offer,2,2),(extra,1,1)):
                    db.execute("""INSERT INTO vendor_availability_event
                        (offer_id,seller_id,version,quantity,grant_id,actor_id,command_key,reported_at)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",(offer,vendor.seller,version,qty,vendor.grant,
                            vendor.actor,str(offer),NOW))
        manager_id = staff(basket,"manager")[0]
        rider_id = staff(basket,"rider")[0]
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
        with make_server("127.0.0.1", PORT, wrapped, server_class=DemoServer, handler_class=QuietHandler) as server:
            server.use_tls(context)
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
                safe_env["ODE_DEMO_PORT"] = str(PORT)
                if two_shops:
                    # The separate worker is in-process staff only and cannot serve browser requests.
                    # No admin/seed credential, sessions or proof codes are passed to the driver.
                    staff_env = {k:v for k,v in os.environ.items() if k not in ("ODE_BROWSER_MODE","ODE_DISPLAY_TEST_CODE")}
                    staff_env["ODE_M2_STAFF"] = "fixture"
                    for vendor,foreign,amount in ((shop,second,20000),(second,shop,28000)):
                        extra = extras[vendor.actor]
                        args = [str(v) for v in (vendor.actor,foreign.actor,manager_id,rider_id,vendor.offer,amount,extra)]
                        worker = subprocess.Popen([sys.executable,"-m","m1.two_shop_worker",*args],env=staff_env,
                                                  stdin=subprocess.PIPE,stdout=subprocess.PIPE)
                        try:
                            subprocess.run(["node","scripts/browser-smoke.mjs",tmp,pin,"partner",str(vendor.offer),
                                            str(vendor.actor)[:8],str(amount),str(extra)],env=safe_env,check=True,timeout=90,
                                           stdin=worker.stdout,stdout=worker.stdin)
                            if worker.wait(timeout=10) != 0:
                                raise RuntimeError("Operator workflow failed")
                        finally:
                            worker.stdin.close()
                            worker.stdout.close()
                            if worker.poll() is None:
                                worker.kill()
                                worker.wait()
                    return
                for source in ("godown","partner"):
                    subprocess.run(["node", "scripts/browser-smoke.mjs", tmp, pin, source],
                                   env=safe_env, check=True, timeout=90)
                with connection.cursor() as cur:
                    cur.execute("""SELECT (SELECT count(*) FROM purchase WHERE slot_id=s.id),
                        (SELECT sum(held) FROM lot WHERE site_id=%s), s.booked,
                        (SELECT count(*) FROM reservation r JOIN lot l ON l.id=r.lot_id WHERE l.site_id=%s)
                        ,(SELECT count(*) FROM partner_request r JOIN purchase p ON p.id=r.order_id
                          WHERE p.slot_id=s.id AND r.offer_id=%s AND p.state='received')
                        FROM slot s WHERE s.id=%s""", (basket.site, basket.site, shop.offer, basket.slot))
                    counts = cur.fetchone()
                print("Purchases, held units, slot bookings, reservations, pending shop requests:", counts)
                if counts != (2,1,2,1,1):
                    raise RuntimeError("Unexpected checkout effects")
            finally:
                server.shutdown()
                thread.join()


if __name__ == "__main__":
    main()
