"""Standalone real HTTPS rehearsal: always allocate a fresh marked cluster and ports."""
from datetime import datetime, timedelta
from http.client import HTTPSConnection
from http.cookies import SimpleCookie
import json
import secrets
import ssl
import unittest
from unittest.mock import patch
from uuid import uuid4

import psycopg
import pyotp

from . import local_owner
from .checkout import IST
from .rehearsal import DB, Shift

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

    def request(self, path, data=None, status=200, *, method="POST", key=None):
        headers = {"Origin":"https://"+self.host}
        if data is not None:
            headers.update({"X-CSRFToken":self.request(self.auth+"csrf")["csrfToken"],
                            "Content-Type":"application/json","Idempotency-Key":key or str(uuid4())})
        headers["Cookie"] = "; ".join(f"{k}={v}" for k,v in self.cookies.items())
        conn = HTTPSConnection(self.host, context=self.tls, timeout=8)
        try:
            conn.request("GET" if data is None else method, path,
                         None if data is None else json.dumps(data), headers)
            response = conn.getresponse()
            body = response.read()
            if response.status!=status or "no-store" not in response.getheader("Cache-Control",""):
                raise AssertionError(f"Expected protected {status}, got {response.status} at {path.split('?')[0]}")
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
        with patch("m1.workforce_factor.verification_time",return_value=self.instant):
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

    def test_shift(self):
        shift = self.shift = Shift(uuid4(), secrets.token_hex(32))
        shift.create(uuid4())
        with self.assertRaises(ValueError):
            Shift(shift.instance, secrets.token_hex(32)).load()
        with shift.running():
            shift.owner()
            self.provision()
            for role, table in (("ode_operator","customer_session"),("ode_checkout","workforce_session")):
                with self.assertRaises(psycopg.errors.InsufficientPrivilege), self.db(role) as db:
                    db.execute("SELECT 1 FROM "+table+" LIMIT 0")
            self.buyer = Portal(shift)
            self.manager = Portal(shift, True)
            with shift.listeners() as (workers, cert):
                for portal in (self.buyer, self.manager):
                    portal.trust(cert)
                    portal.request("/")
                self.buyer.request("/v1/carts",status=401)
                self.manager.request("/v1/workforce/session",status=401)
                first = self.challenge(self.buyer, workers)
                self.buyer.request("/v1/auth/customer/verify", first)
                self.buyer.request("/v1/auth/customer/verify", first, 401)
                self.other = Portal(shift)
                self.other.trust(cert)
                delayed = self.challenge(self.other, workers, "01")
        with shift.running(), shift.listeners() as (workers, cert):
            self.buyer.trust(cert)
            self.other.trust(cert)
            self.other.request("/v1/auth/customer/verify", delayed)
            self.other.request("/v1/auth/logout", {})
            self.other.request("/v1/orders", status=401)
            self.buyer.request("/v1/orders")
            self.assertEqual(self.buyer.request("/demo/site")["siteId"], str(shift.site))
            with self.db() as db:
                self.assertEqual(db.execute("SELECT count(*),sum(units) FROM partner_free_stock").fetchone(), (2,20))
        print("PASS persistent site, distinct grants, TLS origins, stock and restart", flush=True)


if __name__=="__main__":
    unittest.main(verbosity=2)
