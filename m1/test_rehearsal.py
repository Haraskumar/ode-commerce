"""Standalone real HTTPS rehearsal: always allocate a fresh marked cluster and ports."""
from contextlib import ExitStack
from datetime import datetime, timedelta
from http.client import HTTPSConnection
from http.cookies import SimpleCookie
import json
import secrets
import socket
import ssl
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg
import pyotp

from . import local_owner
from .checkout import IST
from .rehearsal import DB, Shift, check_database

AREA = "Bayad, Aravalli, Gujarat"


class Portal:
    def __init__(self, shift, staff=False):
        self.staff = staff
        self.host = f"127.0.0.1:{shift.staff}" if staff else f"localhost:{shift.customer}"
        self.auth = "/v1/workforce/" if staff else "/v1/auth/"
        self.cookies = {}

    def trust(self, cert):
        self.tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.tls.load_verify_locations(cafile=str(cert))

    def request(self, path, data=None, status=200, *, method="POST", key=None, lose_body=False):
        headers = {"Origin":"https://"+self.host}
        if data is not None:
            headers.update({"X-CSRFToken":self.request(self.auth+"csrf")["csrfToken"],
                            "Content-Type":"application/json","Idempotency-Key":key or str(uuid4())})
        headers["Cookie"] = "; ".join(f"{k}={v}" for k,v in self.cookies.items())
        conn = HTTPSConnection(self.host, context=self.tls, timeout=8)
        # Force the actual IPv4 listener, retaining localhost for Host, SNI and certificate checks.
        conn._create_connection = lambda address,*args: socket.create_connection(("127.0.0.1",address[1]),*args)
        try:
            conn.request("GET" if data is None else method, path,
                         None if data is None else json.dumps(data), headers)
            response = conn.getresponse()
            if response.status!=status or "no-store" not in response.getheader("Cache-Control",""):
                raise AssertionError(f"Expected protected {status}, got {response.status} at {path.split('?')[0]}")
            if lose_body:
                return None
            body = response.read()
            for name, header in response.getheaders():
                if name.lower()=="set-cookie":
                    for k,v in SimpleCookie(header).items():
                        if not v["secure"] or not v["httponly"] or v["domain"] or v["path"]!="/":
                            raise AssertionError("unsafe cookie")
                        self.cookies[k] = v.value
            return json.loads(body) if response.getheader("Content-Type","").startswith("application/json") else {}
        finally:
            conn.close()


class Rehearsal(unittest.TestCase):
    def command(self, line, *hidden):
        with patch.object(local_owner, "getpass", side_effect=hidden), patch("builtins.input",return_value="owner"):
            return local_owner.execute(line)

    def owner(self, line, *hidden):
        self.instant += timedelta(seconds=31)
        with patch("m1.workforce.timezone.now",return_value=self.instant):
            return self.command(line, *hidden, self.password, self.device.at(self.instant))

    def provision(self):
        self.password = secrets.token_urlsafe(32)
        self.device = pyotp.TOTP(pyotp.random_base32())
        self.instant = datetime.now(IST)
        invitation = secrets.token_urlsafe(32)
        self.command("bootstrap owner", invitation)
        self.command("enrol owner", invitation, self.password, self.device.secret, self.device.now())
        self.owner(f'area "{AREA}" "Test godown" on')
        self.owner(f"slot {self.instant.date()} 10")
        self.sellers = [uuid4(), uuid4()]
        for i, shop in enumerate(self.sellers):
            self.owner(f'shop {shop} "Shop {i}" 12 4 on')
        self.offers = []
        for name, price in (("Rice",4000),("Dal",3000)):
            sku = uuid4()
            self.owner(f'sku {sku} {name} "1 pack" off')
            offer = self.owner(f"offer {self.sellers[0]} {sku} {price} 12000 on on")["id"]
            self.owner(f"stock {offer} 10")
            self.offers.append(str(offer))

    def challenge(self, portal, workers, suffix="00"):
        sent = portal.request("/v1/auth/customer/challenges",
                              {"phone":"+120255501"+suffix,"purpose":"customer_login"},202)
        self.assertEqual(set(sent), {"purpose","challengeId"})
        generation, code = self.shift.message(workers, suffix)
        self.assertEqual(generation, sent["challengeId"])
        self.assertIsNone(self.shift.message(workers, suffix))
        return sent | {"code":code}

    def db(self, role="ode_checkout"):
        return psycopg.connect(host="127.0.0.1", port=self.shift.port, user=role, dbname=DB,
                               password=self.shift.derive(role), connect_timeout=3)

    def onboard(self, cert, login, role, scope):
        token = secrets.token_urlsafe(32)
        actor = self.owner(f"create {login}", token)
        self.owner(f"grant {login} {role} {scope}")
        portal = Portal(self.shift, True)
        portal.trust(cert)
        result = portal.request(portal.auth+"activate",
                                {"login":login,"invitation":token,"password":secrets.token_urlsafe(32)})
        portal.request(portal.auth+"confirm", {"code":pyotp.parse_uri(result["provisioningUri"]).now()})
        self.assertEqual(portal.request(portal.auth+"session")["principalId"], str(actor))
        portal.actor = str(actor)
        return portal

    def quote(self):
        call = self.buyer.request
        site = str(self.shift.site)
        address = str(uuid4())
        call("/v1/addresses/"+address, {"expectedVersion":0,"saved":False,"siteId":site,"locality":AREA,
             "address":"Fictional stop","landmark":"","contact":"Knock"},method="PUT")
        cart = call("/v1/carts",{"siteId":site},201)
        self.items = [{"offerId":offer,"quantity":qty} for offer,qty in zip(self.offers,(2,1))]
        self.items.sort(key=lambda item:item["offerId"])
        for item in self.items:
            cart = call("/v1/carts/"+cart["cartId"]+"/items", item | {"cartVersion":cart["cartVersion"]})
        q = call("/v1/address-quotes",{"cartId":cart["cartId"],"cartVersion":cart["cartVersion"],
                 "delivery":"immediate","locality":AREA,"addressId":address,"addressVersion":1},201)
        return {"quoteId":q["quoteId"],"cartVersion":q["cartVersion"],"method":"cod"}

    def intake(self, paused, version):
        result = self.manager.request("/v1/staff/intake")["sites"]
        self.assertEqual(result,[{"siteId":str(self.shift.site),"paused":paused,"version":version}])

    def begin(self, cert):
        self.shop = self.onboard(cert,"alpha","vendor",self.sellers[0])
        self.wrong = self.onboard(cert,"bravo","vendor",self.sellers[1])
        self.manager = self.onboard(cert,"manager","manager",self.shift.site)
        self.rider = self.onboard(cert,"rider","rider",self.shift.site)
        self.alt = self.onboard(cert,"other","rider",self.shift.site)
        self.people = [self.shop,self.wrong,self.manager,self.rider,self.alt]
        for offer in self.offers:
            self.shop.request("/v1/vendor/offers/"+offer+"/availability",
                              {"expectedVersion":0,"indicativeQuantity":10},method="PUT")
        self.intake(False,0)
        self.rider.request("/v1/staff/intake",status=403)
        self.manager.request("/v1/staff/intake",{},405)
        self.payload, self.key = self.quote(), str(uuid4())
        self.stale = self.quote()
        # Simulate loss after the server commits; never use the response to recover.
        self.buyer.request("/v1/orders",self.payload,201,key=self.key,lose_body=True)
        self.owner("intake pause 0 shift_check")
        self.assertTrue(self.owner("intake pause 0 shift_check")["replay"])
        self.intake(True,1)
        self.revoked = self.onboard(cert,"revoked","rider",self.shift.site)
        self.owner(f"revoke revoked rider {self.shift.site}")

    def finish(self, cert):
        for portal in self.people+[self.revoked]:
            portal.trust(cert)
        self.revoked.request("/v1/workforce/session",status=401)
        self.intake(True,1)
        for portal in (self.manager,self.buyer):
            self.assertEqual(portal.request("/ready"),{"ok":True})
        call = self.buyer.request
        self.assertEqual(call("/v1/orders",self.stale,409)["error"],"intake_paused")
        self.assertEqual(call("/v1/orders",self.stale,409,key=self.key)["error"],"key_conflict")
        receipt = call("/v1/orders",self.payload,key=self.key)
        self.assertEqual((receipt["payablePaise"],receipt["feePaise"]),(12000,1000))
        order = receipt["orderId"]
        self.assertEqual([r["orderId"] for r in call("/v1/orders")["orders"]],[order])
        with self.db() as db:
            self.assertEqual(db.execute("""SELECT count(*),sum(booked),(SELECT count(*) FROM partner_request),
                (SELECT count(*) FROM command_result) FROM purchase JOIN slot ON slot.id=slot_id""").fetchone(),(1,1,1,1))
        shop = "/v1/vendor/requests/"+order+"/"
        manager = "/v1/staff/delivery/orders/"+order+"/"
        task = "/v1/staff/delivery/tasks/"+order+"/"
        self.version = 1

        def write(portal,path,**fields):
            result = portal.request(path,{"expectedVersion":self.version,**fields})
            self.version = result["version"]

        write(self.shop,shop+"accept",prepMinutes=7)
        write(self.shop,shop+"ready",packedAndChecked=True,items=self.items)
        write(self.manager,manager+"assign",riderId=self.alt.actor)
        write(self.manager,manager+"assign",riderId=self.rider.actor)
        self.alt.request("/v1/workforce/tasks/"+order,status=404)
        write(self.shop,shop+"collection",handedOver=True,riderId=self.rider.actor,items=self.items)
        write(self.rider,task+"shop-pickup",items=self.items,received=True)
        proof = call("/v1/orders/"+order+"/delivery-code")
        ref = str(uuid4())
        write(self.rider,task+"collect",amountPaise=12000,collectionRef=ref)
        write(self.rider,task+"deliver",proofId=proof["proofId"],code=proof["code"])
        write(self.manager,manager+"handover",actualPaise=12000,collectionRef=ref,handoverRef=str(uuid4()))
        self.assertEqual(call("/v1/orders/"+order)["state"],"delivered")
        self.close()
        self.owner("intake resume 1 close_checked")
        self.owner("intake pause 0 shift_check")
        self.intake(False,2)
        second = call("/v1/orders",self.quote(),201)["orderId"]
        report = "/v1/vendor/requests/"+second+"/shortage"
        self.wrong.request(report,{"expectedVersion":1},404)
        key = str(uuid4())
        for _ in range(2):
            self.shop.request(report,{"expectedVersion":1},key=key)
        self.assertTrue(call("/v1/orders/"+second)["onHold"])
        self.manager.request("/v1/staff/followup/"+second+"/review",{"expectedVersion":2})
        case, = self.manager.request("/v1/staff/partner-exceptions")["requests"]
        self.assertTrue(case["reviewedAt"] and case["partnerState"]=="stock_shortage")
        call("/v1/orders/"+second+"/cancel",{"expectedVersion":2})

    def close(self):
        report = self.manager.request("/v1/staff/delivery/daily-cod")["totals"]
        with self.db("ode_operator") as db:
            facts = db.execute("""SELECT (SELECT sum(amount_paise) FROM cod_collection),
                (SELECT sum(actual_paise) FROM cash_ack),
                (SELECT count(*) FROM delivery_task WHERE phase='delivered' AND holder_id IS NULL)""").fetchone()
            self.assertEqual(facts,(12000,12000,1))
            self.assertEqual((report["collectedPaise"],report["acknowledgedPaise"],report["closingPaise"]),
                             (facts[0],facts[1],0))
            units = {str(k):v for k,v in db.execute("SELECT offer_id,units FROM partner_free_stock")}
            self.assertEqual([units[i] for i in self.offers],[8,9])
        with self.db("ode_provision") as db:
            self.assertEqual(db.execute("""SELECT version,paused,reason,is_owner,happened_at IS NOT NULL
                FROM ode_setup.intake_event e JOIN workforce_account a ON a.principal_id=e.actor_id
                ORDER BY version""").fetchall()[0], (1,True,"shift_check",True,True))

    def test_shift(self):
        shift = self.shift = Shift(uuid4(), secrets.token_hex(32))
        shift.create(uuid4())
        with self.assertRaises(ValueError):
            Shift(shift.instance, secrets.token_hex(32)).load()
        with shift.running():
            shift.owner()
            self.provision()
            with self.db() as db:
                with self.assertRaises(ValueError):
                    check_database(db.cursor(),uuid4(),shift.site,"ode_checkout")
                with patch("m1.rehearsal.migrations",return_value=[]), self.assertRaises(ValueError):
                    check_database(db.cursor(),shift.instance,shift.site,"ode_checkout")
            for role, table in (("ode_operator","customer_session"),("ode_checkout","workforce_session")):
                with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.db(role) as db:
                    db.execute("SELECT 1 FROM "+table+" LIMIT 0")
            self.buyer = Portal(shift)
            self.manager = Portal(shift, True)
            with shift.listeners() as (workers, cert):
                for portal in (self.buyer, self.manager):
                    portal.trust(cert)
                    portal.request("/")
                # Browsers may preconnect and send no request. An idle TLS client
                # must not monopolize the only listener or prevent a clean stop.
                with socket.create_connection(("127.0.0.1", shift.staff),timeout=8) as tcp:
                    with self.manager.tls.wrap_socket(tcp,server_hostname="127.0.0.1"):
                        self.assertEqual(self.manager.request("/live"),{"ok":True})
                self.buyer.request("/v1/carts",status=401)
                self.manager.request("/v1/workforce/session",status=401)
                first = self.challenge(self.buyer, workers)
                self.buyer.request("/v1/auth/customer/verify", first)
                self.buyer.request("/v1/auth/customer/verify", first, 401)
                self.other = Portal(shift)
                self.other.trust(cert)
                delayed = self.challenge(self.other, workers, "01")
                self.begin(cert)
        with shift.running(), shift.listeners() as (workers, cert):
            self.buyer.trust(cert)
            self.other.trust(cert)
            self.other.request("/v1/auth/customer/verify", delayed)
            self.assertEqual(self.other.request("/v1/orders")["orders"],[])
            committed, = self.buyer.request("/v1/orders")["orders"]
            self.other.request("/v1/orders/"+committed["orderId"],status=404)
            self.other.request("/v1/auth/logout", {})
            self.other.request("/v1/orders", status=401)
            self.buyer.request("/v1/orders")
            self.assertEqual(self.buyer.request("/demo/site")["siteId"], str(shift.site))
            with self.db() as db:
                self.assertEqual(db.execute("SELECT count(*),sum(units) FROM partner_free_stock").fetchone(), (2,20))
            self.finish(cert)
        # Stop this test database only, leaving both WSGI workers alive.
        with ExitStack() as workers:
            with shift.running():
                _, cert = workers.enter_context(shift.listeners())
                for portal in (self.manager,self.buyer):
                    portal.trust(cert)
                    portal.request("/ready")
                self.intake(False,2)
                self.close()
            for portal in (self.manager,self.buyer):
                self.assertEqual(portal.request("/live"),{"ok":True})
                self.assertEqual(portal.request("/ready",status=503),{"ok":False})
            with shift.running():
                for portal in (self.manager,self.buyer):
                    portal.request("/ready")
                self.close()
        print("PASS live/ready through stopped and recovered PostgreSQL; pause remains healthy")
        print("PASS TLS MFA: one 12000 checkout and slot, pause/restart/replay, reassignment, COD 12000/12000, resume, restart")


if __name__=="__main__":
    unittest.main(verbosity=2)
