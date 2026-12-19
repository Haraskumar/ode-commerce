"""N1A Windows integration runner. Two new clusters, no existing DB or user configuration."""
from contextlib import contextmanager, redirect_stdout
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

import psycopg
from psycopg import sql
import pyotp

from . import local_owner
from .checkout import Denied
from .db_grants import owner_grants, runtime_grants
from .sandbox import PG, ROOT


@contextmanager
def cluster():
    folder = Path(tempfile.mkdtemp(dir=ROOT / ".tmp", prefix="owner-test-"))
    data = folder / "data"
    env = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("PG", "ODE_", "DJANGO_"))}
    env.update(ODE_LOCAL_MODE="synthetic-owner", ODE_LOCAL_SITE=str(BAYAD))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    state = {k: secrets.token_hex(32) for k in ("admin", "provision", "django", "key", "password")}
    state.update(seed=pyotp.random_base32(), data=str(data), port=port)
    init = folder / "init-password"
    init.write_text(state["admin"], encoding="ascii")
    try:
        subprocess.run([PG / "initdb.exe", "-D", data, "-U", local_owner.ADMIN, "-A", "scram-sha-256",
                        "--pwfile", init, "--locale=C", "--encoding=UTF8"], env=env, check=True,
                       stdout=subprocess.DEVNULL)
    finally:
        init.unlink(missing_ok=True)
    ctl = [PG / "pg_ctl.exe", "-D", data, "-w"]

    def start():
        subprocess.run([*ctl, "-l", folder / "server.log", "-o", f"-h 127.0.0.1 -p {port}", "start"],
                       env=env, check=True)

    def stop():
        subprocess.run([*ctl, "-m", "fast", "stop"], env=env, check=True)

    def child(phase, **extra):
        subprocess.run([sys.executable, "-m", "m1.test_local_owner", phase], env=env | extra,
                       input=json.dumps(state), text=True, check=True)

    start()
    try:
        yield state, child, start, stop
    finally:
        stop()
        print("Stopped isolated cluster:", folder, flush=True)


BAYAD, ODE, SHOP_A, SHOP_B, SHOP_C, SKU = [UUID(int=i) for i in range(1, 7)]
BAYAD_NAME = "Bayad, Aravalli, Gujarat"
ODE_NAME = "Ode, Anand, Gujarat"


def admin(state, name):
    return psycopg.connect(host="127.0.0.1", port=state["port"], user=local_owner.ADMIN,
                            password=state["admin"], dbname=name, autocommit=True)


def disposable():
    with cluster() as (state, child, _, _):
        runtime = secrets.token_hex(32)
        with admin(state, "postgres") as db:
            if Path(db.execute("SHOW data_directory").fetchone()[0]).resolve() != Path(state["data"]).resolve():
                raise AssertionError("wrong cluster")
            db.execute("CREATE DATABASE ode_m1_test")
            for role, password in (("ode_fixture",state["admin"]), ("ode_provision",state["provision"]),
                                   ("ode_checkout",runtime)):
                db.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(role), sql.Literal(password)))
        child("test-migrate")
        with admin(state, "ode_m1_test") as db:
            runtime_grants(db, workforce=True, combined=False)
            owner_grants(db)
        child("orders", DJANGO_SETTINGS_MODULE="m1.settings", ODE_M1_SYNTHETIC="disposable",
              ODE_M1_AUTH_MODE="local_test", ODE_M1_AUTH_KEY=secrets.token_hex(32), ODE_M2_STAFF="fixture",
              ODE_M1_PORT=str(state["port"]), ODE_M1_ROLE="ode_checkout", ODE_M1_PASSWORD=runtime,
              ODE_WORKFORCE_ADMIN_PASSWORD=state["provision"], ODE_M1_FIXTURE_PASSWORD=state["admin"],
              ODE_WORKFORCE_ACTIVE="local", ODE_WORKFORCE_KEYS=json.dumps({"local":state["key"]}))


def run():
    with cluster() as (state, child, start, stop):
        child("migrate")
        child("migrate")
        with admin(state, local_owner.DATABASE) as db:
            for table in ("workforce_account","site","zone","seller","offer","partner_verified_stock"):
                assert db.execute(sql.SQL("SELECT count(*) FROM {}").format(sql.Identifier(table))).fetchone() == (0,)
            for role in ("ode_operator","ode_checkout","ode_provision"):
                assert db.execute("""SELECT has_column_privilege(%s,'partner_verified_stock','units','UPDATE'),
                    has_column_privilege(%s,'partner_verified_stock','units','INSERT'),
                    has_table_privilege(%s,'ode_setup.event','UPDATE,DELETE'),
                    has_column_privilege(%s,'offer','unit_paise','UPDATE'),
                    has_function_privilege(%s,'ode_setup.verify_stock(uuid,uuid,uuid,integer)','EXECUTE')""",
                    (role,)*5).fetchone() == (False,False,False,role=="ode_provision",role=="ode_provision")
            assert db.execute("""SELECT has_column_privilege('ode_provision','workforce_account','factor','UPDATE'),
                    has_column_privilege('ode_provision','purchase','state','UPDATE'),
                    has_column_privilege('ode_provision','partner_site','site_id','UPDATE'),
                    has_column_privilege('ode_provision','slot','booked','UPDATE')""").fetchone() == (False,)*4
        child("setup")
        with admin(state, local_owner.DATABASE) as db:
            assert db.execute("""SELECT count(*) FROM ode_setup.event e JOIN workforce_account a
                ON a.principal_id=e.actor_id AND a.is_owner WHERE action='stock'
                AND details->>'units'='2' AND reason='verified_count'""").fetchone() == (1,)
        child("reconnect")
        stop()
        start()
        child("restart")
        child("ode", ODE_LOCAL_SITE=str(ODE))
    disposable()


def phase(name, state):
    local_owner.DATA = Path(state["data"])
    if name == "test-migrate":
        from django.conf import settings
        settings.configure(INSTALLED_APPS=["m1"], USE_TZ=True, DATABASES={"default": {
            **local_owner.database(state["port"],local_owner.ADMIN,state["admin"]), "NAME":"ode_m1_test"}})
        local_owner.django.setup()
        local_owner.call_command("migrate", interactive=False, verbosity=0)
    elif name == "migrate":
        with patch.object(local_owner, "getpass", side_effect=[state["admin"], state["provision"]]), \
                patch.object(sys.stdin, "isatty", return_value=True):
            sys.argv[1:] = ["migrate"]
            local_owner.main()
    else:
        from django.conf import settings
        if name == "orders":
            local_owner.django.setup()
            settings.ODE_OWNER_SITE = BAYAD
        else:
            port = local_owner.local_port()
            with patch.dict(os.environ, ODE_M1_SYNTHETIC="disposable"):
                with unittest.TestCase().assertRaises(ValueError):
                    local_owner.local_port()
            with patch.dict(os.environ, ODE_LOCAL_MODE=""):
                with unittest.TestCase().assertRaises(ValueError):
                    local_owner.local_port()
            with patch.object(local_owner, "getpass", side_effect=[state["provision"],state["django"],state["key"]]):
                local_owner.configure_console(port)
        from django.db import connections
        try:
            suite = unittest.TestSuite([OwnerProof(name)])
            OwnerProof.state = state
            if not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful():
                raise SystemExit(1)
        finally:
            connections.close_all()


class OwnerProof(unittest.TestCase):
    def setUp(self):
        self.instant = datetime(2026,12,8,6,30,tzinfo=timezone.utc) + timedelta(days={
            "setup":0, "reconnect":1, "restart":2, "ode":3, "orders":0}[self._testMethodName])
        self.enterContext(patch("m1.workforce.timezone.now", side_effect=lambda: self.instant))
        self.auth = pyotp.TOTP(self.state["seed"])

    def command(self, line, *hidden):
        with patch.object(local_owner, "getpass", side_effect=hidden), patch("builtins.input", return_value="owner"):
            return local_owner.execute(line)

    def owner(self, line, *hidden):
        self.instant += timedelta(seconds=31)
        return self.command(line, *hidden, self.state["password"], self.auth.at(self.instant))

    def bootstrap(self):
        invitation = secrets.token_urlsafe(32)
        principal = self.command("bootstrap owner", invitation)
        with self.assertRaises(Denied):
            self.command("bootstrap another", secrets.token_urlsafe(32))
        if self._testMethodName == "orders":
            from django.db import connection, transaction
            from . import workforce
            with transaction.atomic(), connection.cursor() as cur:
                setup, session = workforce.authenticate(cur, "activate", {
                    "login":"owner", "invitation":invitation, "password":self.state["password"]}, "")
                self.auth = pyotp.TOTP(setup["setupKey"])
                workforce.authenticate(cur, "confirm", {"code":self.auth.at(self.instant)}, session)
            return
        with self.assertRaises(Denied):
            self.command("enrol owner", invitation, self.state["password"], self.state["seed"], "bad")
        self.assertEqual(self.command("enrol owner", invitation, self.state["password"],
                                      self.state["seed"], self.auth.at(self.instant)), principal)

    def setup(self):
        from django.conf import settings
        from .identity import local_enabled
        self.assertFalse(local_enabled())
        self.assertFalse(settings.ODE_DISPOSABLE or settings.WORKFORCE_WEB or settings.ODE_BROWSER_DEMO
                         or settings.M1_ALLOW_SYNTHETIC_ACTOR or settings.M2_ALLOW_SYNTHETIC_STAFF)
        self.bootstrap()
        _, offers = self.populate()
        self.owner(f"stock {offers[0]} 2")
        self.owner(f"grant alpha vendor {SHOP_A}")
        self.owner(f'area "{BAYAD_NAME}" "Test godown" on')
        self.owner("slot 2026-12-08 6")
        self.owner(f'shop {SHOP_A} "Shop A" 12 4 on')
        self.owner(f'sku {SKU} "Test soap" "100 g" off')
        self.assertEqual(self.owner(f"offer {SHOP_A} {SKU} 7500 12000 on on")["id"], offers[0])
        with self.assertRaises(Denied):
            self.owner(f'sku {SKU} "Rename shared product" "100 g" off')
        with self.assertRaises(Denied):
            self.command("show", self.state["password"], self.auth.at(self.instant))
        with self.assertRaises(ValueError):
            self.owner(f"offer {SHOP_A} {SKU} 12001 12000 on on")
        with self.assertRaises(ValueError):
            self.owner(f"stock {offers[0]} -1")
        with self.assertRaises(ValueError):
            self.owner(f"stock {offers[0]}")
        view = self.owner("show")
        self.snapshot.write_text(json.dumps(view, default=str), encoding="utf-8")

    @property
    def snapshot(self):
        return Path(self.state["data"]).parent / "synthetic-ids.json"

    def populate(self):
        self.owner(f'area "{BAYAD_NAME}" "Test godown" on')
        self.owner("slot 2026-12-08 6")
        for seller, label in ((SHOP_A,"Shop A"), (SHOP_B,"Shop B")):
            self.owner(f'shop {seller} "{label}" 12 4 on')
        accounts = {}
        for login, role, scope in (("alpha","vendor",SHOP_A), ("bravo","vendor",SHOP_B),
                                   ("manager","manager",BAYAD), ("rider","rider",BAYAD)):
            token = secrets.token_urlsafe(32)
            accounts[login] = self.owner(f"create {login}", token)
            self.owner(f"grant {login} {role} {scope}")
            if login == "alpha" and self._testMethodName == "setup":
                password = secrets.token_urlsafe(32)
                device = pyotp.TOTP(pyotp.random_base32())
                self.command("enrol alpha", token, password, device.secret, device.at(self.instant))
                self.instant += timedelta(seconds=31)
                with patch("builtins.input",return_value="alpha"), patch.object(local_owner,"getpass",
                        side_effect=[password,device.at(self.instant)]), self.assertRaises(Denied) as denied:
                    local_owner.execute(f"stock {uuid4()} 1")
                self.assertEqual(denied.exception.body["error"], "owner_required")
        self.owner(f'sku {SKU} "Test soap" "100 g" off')
        offers = [self.owner(f"offer {shop} {SKU} {price} 12000 on on")["id"]
                  for shop, price in ((SHOP_A,7500),(SHOP_B,11000))]
        return accounts, offers

    def reconnect(self):
        view = self.owner("show")
        self.assertEqual(json.dumps(view, default=str), self.snapshot.read_text(encoding="utf-8"))
        self.assertEqual(view["area"]["locality"], BAYAD_NAME)
        self.assertEqual(len(view["shops"]), 2)
        self.assertEqual(len(view["grants"]), 4)
        self.assertEqual(len(view["offers"]), 2)
        self.assertEqual(view["slots"][0]["capacity"], 6)
        self.assertEqual({o["sku_id"] for o in view["offers"]}, {SKU})
        self.assertEqual({o["seller_id"] for o in view["offers"]}, {SHOP_A,SHOP_B})
        self.assertEqual({o["unit_paise"] for o in view["offers"]}, {7500,11000})
        self.assertEqual([o["ceiling"] for o in view["offers"]], [2,None])

    def restart(self):
        self.reconnect()
        self.instant += timedelta(seconds=31)
        output = StringIO()
        code = self.auth.at(self.instant)
        with patch.object(local_owner,"getpass",side_effect=[self.state["password"],code]), \
                patch("builtins.input",side_effect=["show","owner","quit"]), redirect_stdout(output):
            local_owner.console()
        self.assertIn(BAYAD_NAME,output.getvalue())
        for private in ("password","key","seed","provision"):
            self.assertFalse(self.state[private] in output.getvalue())
        self.owner("hold-factor alpha")
        self.assertEqual(self.owner("status alpha")["status"], "held")
        with self.assertRaises(Denied):
            self.owner("reinvite alpha",secrets.token_urlsafe(32))

    def ode(self):
        self.owner(f'area "{ODE_NAME}" "Other godown" on')
        self.owner(f'shop {SHOP_C} "Shop C" 20 5 on')
        self.owner(f"offer {SHOP_C} {SKU} 9000 12000 on on")
        view = self.owner("show")
        self.assertEqual(view["area"]["locality"], ODE_NAME)
        self.assertEqual([o["seller_id"] for o in view["offers"]], [SHOP_C])
        self.assertEqual(view["grants"], [])
        for line in (f'area "{BAYAD_NAME}" "Rename" on', f'shop {SHOP_A} "Move" 12 4 on',
                     f"grant alpha vendor {SHOP_A}", f"grant rider rider {BAYAD}",
                     f"offer {SHOP_A} {SKU} 1 1 on on"):
            with self.assertRaises(Denied):
                self.owner(line)

    def orders(self):
        from django.test import Client, override_settings
        from . import partner
        from .fixture import NOW
        from .identity import LOGIN, mailbox
        from .lock_fixture import observe_overlap
        from .packing_fixture import checked, post
        from .urls import LocalSessionChannel, SyntheticStaff

        self.bootstrap()
        accounts, (first, second) = self.populate()
        buyer = Client(**{"ode.local_session":LocalSessionChannel(), "ode.clock":lambda:NOW})
        phone = "+12025550180"
        challenge = checked(post(buyer,"/v1/auth/customer/challenges",{"phone":phone,"purpose":LOGIN}),202)
        checked(post(buyer,"/v1/auth/customer/verify",
                     {**challenge,"code":mailbox.take(phone,challenge["challengeId"])}),200)

        def staff(actor):
            return Client(**{"ode.staff_actor":SyntheticStaff(actor), "ode.clock":lambda:NOW})

        alpha, bravo = staff(accounts["alpha"]), staff(accounts["bravo"])

        def report(client, offer, version, quantity, status=200):
            checked(client.put(f"/v1/vendor/offers/{offer}/availability",
                {"expectedVersion":version,"indicativeQuantity":quantity},content_type="application/json",
                HTTP_IDEMPOTENCY_KEY=str(uuid4())),status)

        def browse(site):
            page = checked(buyer.get("/v1/catalogue", {"siteId":site,"source":"partner"}),200)
            return {item["offerId"]: item["unitPaise"] for item in page["items"]}

        def add(site, offer, quantity, status):
            cart = checked(post(buyer,"/v1/carts",{"siteId":str(site)}),201)
            return checked(post(buyer,f"/v1/carts/{cart['cartId']}/items",
                {"offerId":str(offer),"quantity":quantity,"cartVersion":cart["cartVersion"]}),status)

        def order(site, locality, offer, quantity):
            cart = add(site,offer,quantity,200)
            quote = checked(post(buyer,"/v1/quotes",{"cartId":cart["cartId"],"cartVersion":cart["cartVersion"],
                "delivery":"immediate","locality":locality}),201)
            payload = {"quoteId":quote["quoteId"],"cartVersion":quote["cartVersion"],"method":"cod"}
            receipt = checked(post(buyer,"/v1/orders",payload,quote["quoteId"]),201)
            self.assertEqual(receipt,checked(post(buyer,"/v1/orders",payload,quote["quoteId"]),200))
            self.assertEqual(receipt["route"],"shop_direct")
            return receipt["orderId"]

        def accept(client, ref):
            return post(client,f"/v1/vendor/requests/{ref}/accept",{"expectedVersion":1,"prepMinutes":7},ref)

        def cancel(ref):
            for _ in range(2):
                checked(post(buyer,f"/v1/orders/{ref}/cancel",{"expectedVersion":2},ref+"-cancel"),200)

        report(bravo,first,0,1,404)
        report(alpha,first,0,5)
        ref = order(BAYAD,BAYAD_NAME,first,1)
        self.assertEqual(checked(accept(alpha,ref),409)["partnerState"],"stock_shortage")
        cancel(ref)
        self.owner(f"stock {first} 2")
        report(alpha,first,1,0)
        add(BAYAD,first,1,409)
        report(alpha,first,2,5)
        report(bravo,second,0,1)
        add(BAYAD,first,3,409)
        self.owner(f"offer {SHOP_B} {SKU} 10000 12000 on off")
        self.assertEqual(browse(BAYAD), {str(first):7500})
        self.owner(f"offer {SHOP_B} {SKU} 10000 12000 on on")
        self.assertEqual(browse(BAYAD), {str(first):7500,str(second):10000})
        ref = order(BAYAD,BAYAD_NAME,first,2)
        checked(accept(bravo,ref),404)

        def unsafe_correction():
            with self.assertRaises(Denied) as denied:
                self.owner(f"stock {first} 1")
            self.assertEqual(denied.exception.body["error"],"below_committed_quantity")

        accepted,_ = observe_overlap(self,partner,"lock_supply",lambda:accept(alpha,ref),unsafe_correction)
        self.assertEqual(checked(accepted,200)["partnerState"],"accepted")
        self.assertEqual(checked(accept(alpha,ref),200),accepted.json())
        self.owner(f"offer {SHOP_A} {SKU} 7500 12000 on on")
        self.owner("slot 2026-12-08 6")
        with self.assertRaises(Denied):
            self.owner("slot 2026-12-08 0")
        view = self.owner("show")
        self.assertEqual(view["slots"][0]["booked"],1)
        self.assertEqual(view["offers"][0]["free"],0)
        add(BAYAD,first,1,409)
        cancel(ref)
        self.assertEqual(self.owner("show")["offers"][0]["free"],2)
        self.owner(f"stock {first} 0")
        add(BAYAD,first,1,409)

        with override_settings(ODE_OWNER_SITE=ODE):
            from .test_workforce import Worker
            from .web_config import WORKFORCE_SETTINGS

            self.ode()
            self.owner("slot 2026-12-08 3")
            invitation = secrets.token_urlsafe(32)
            self.owner("create charlie",invitation)
            self.owner(f"grant charlie vendor {SHOP_C}")
            third = self.owner("show")["offers"][0]["id"]
            with self.assertRaises(Denied):
                self.owner(f"stock {first} 3")
            self.owner(f"stock {third} 1")
            with override_settings(**WORKFORCE_SETTINGS):
                charlie = Worker()
                charlie.start("charlie",invitation)
                charlie.confirm()
                checked(charlie.post(f"/v1/vendor/offers/{third}/availability",
                    {"expectedVersion":0,"indicativeQuantity":1},method="PUT",HTTP_IDEMPOTENCY_KEY=str(uuid4())),200)
                with self.assertRaises(Denied):
                    self.owner("show")
            self.assertEqual(browse(ODE), {str(third):9000})
            self.assertEqual(browse(BAYAD), {str(second):10000})
            add(ODE,second,1,404)
            ref = order(ODE,ODE_NAME,third,1)
            checked(accept(alpha,ref),404)
            with override_settings(**WORKFORCE_SETTINGS):
                reply = charlie.post(f"/v1/vendor/requests/{ref}/accept",{"expectedVersion":1,"prepMinutes":7},
                                     HTTP_IDEMPOTENCY_KEY=ref,**{"ode.clock":lambda:NOW})
                self.assertEqual(checked(reply,200)["partnerState"],"accepted")
            cancel(ref)


if __name__ == "__main__":
    if len(sys.argv) == 1:
        run()
    else:
        phase(sys.argv[1], json.load(sys.stdin))
