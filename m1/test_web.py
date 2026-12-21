"""Browser transport contracts with Django's CSRF checks enabled (not a real browser)."""
from datetime import timedelta
from uuid import uuid4
from copy import deepcopy
import base64
import hashlib
import json
import secrets
import unittest

from django.conf import settings
from django.test import Client, override_settings

from .fixture import Basket, NOW, fixture_db
from .identity import LOGIN, keyed, mailbox
from .tests import race
from .urls import SyntheticActor
from .web_config import AUTHORITY, COOKIE, DEMO_PHONE, ORIGIN, WEB_SETTINGS


class Browser:
    def __init__(self):
        self.now = NOW
        self.client = Client(enforce_csrf_checks=True, HTTP_HOST=AUTHORITY,
                             **{"ode.clock": lambda: self.now})
        self.csrf = self.get("/v1/auth/csrf").json()["csrfToken"]

    def get(self, path, **extra):
        return self.client.get(path, secure=True, **extra)

    def send(self, method, path, data, *, csrf=True, origin=ORIGIN, **extra):
        headers = {"HTTP_ORIGIN": origin, **extra}
        if csrf:
            headers["HTTP_X_CSRFTOKEN"] = self.csrf if csrf is True else csrf
        return self.client.generic(method, path, json.dumps(data),
                                   content_type="application/json", secure=True, **headers)

    def destination(self, site):
        key = str(uuid4())
        response = self.send("PUT","/v1/addresses/"+key,{"siteId":str(site),"locality":"synthetic-ode",
            "address":"Fictional house A","landmark":"","contact":"Knock on the blue door",
            "saved":False,"expectedVersion":0})
        if response.status_code != 200:
            raise AssertionError(f"destination failed: {response.status_code}")
        return {"addressId":key,"addressVersion":response.json()["version"]}

    def login(self, phone):
        sent = self.send("POST", "/v1/auth/customer/challenges", {"phone":phone,"purpose":LOGIN})
        fields = sent.json()
        if sent.status_code != 202 or set(fields) != {"challengeId","purpose"}:
            raise AssertionError("unexpected challenge response")
        code = mailbox.take(phone, fields["challengeId"])
        verified = self.send("POST", "/v1/auth/customer/verify", {**fields,"code":code})
        self.csrf = self.get("/v1/auth/csrf").json()["csrfToken"]
        return verified


class WebTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(override_settings(**WEB_SETTINGS, ODE_BROWSER_DEMO=True, ODE_DISPLAY_TEST_CODE=False))
        self.a = Browser()

    def test_health_bounded_and_redacted(self):
        from unittest.mock import patch
        from django.db import OperationalError
        from uuid import UUID
        marker = "SYNTHETIC_PRIVATE_MARKER"
        with patch("m1.health.connection.cursor",side_effect=OperationalError(marker)):
            self.assertEqual(self.a.get("/live").json(),{"ok":True})
            with self.assertLogs("ode.health",level="ERROR") as logs:
                failed = self.a.get("/ready?private="+marker,HTTP_X_REQUEST_ID=marker,HTTP_COOKIE="test="+marker)
            reference = failed["X-Request-ID"]
            self.assertEqual(str(UUID(reference)),reference)
            self.assertEqual((failed.status_code,failed.json()),(503,{"ok":False}))
            self.assertIn(reference,logs.output[0])
            self.assertNotIn(marker,str(logs.output)+str(failed.headers)+str(failed.content))
        recovered = self.a.get("/ready")
        self.assertEqual((recovered.status_code,recovered.json()),(200,{"ok":True}))
        self.assertNotEqual(recovered["X-Request-ID"],reference)
        with patch("m1.health.dependencies",side_effect=ValueError(marker)), self.assertLogs("ode.health") as logs:
            self.assertEqual(self.a.get("/ready").status_code,503)
            self.assertIn("configuration_or_grants",logs.output[0])
            self.assertNotIn(marker,logs.output[0])

    def test_occupied_demo_port_fails_at_bind(self):
        from .browser_demo import DemoServer, QuietHandler
        with DemoServer(("127.0.0.1",0),QuietHandler) as occupied:
            with self.assertRaisesRegex(OSError,f"port {occupied.server_port} already in use"):
                with DemoServer(occupied.server_address,QuietHandler):
                    self.fail("Second listener unexpectedly bound")

    def test_web_cookie_attributes_rotation_logout_and_expiry(self):
        a = self.a
        self.assertEqual(a.login("+12025550151").json(), {"authenticated":True})
        cookie = a.client.cookies[COOKIE]
        for flag in ("secure","httponly"):
            self.assertTrue(cookie[flag])
        self.assertEqual((cookie["domain"],cookie["path"],cookie["samesite"]), ("","/","Lax"))
        self.assertEqual(int(cookie["max-age"]), settings.LOGIN_SESSION_SECONDS)
        saved = cookie.value
        old_csrf = a.csrf
        rotated = a.login("+12025550151")
        self.assertEqual(rotated.status_code,200)
        self.assertFalse(saved == a.client.cookies[COOKIE].value)
        self.assertEqual(rotated["Cache-Control"],"no-store")
        self.assertEqual(a.send("POST","/v1/auth/logout",{},csrf=old_csrf).status_code,403)
        retained = Browser()
        retained.client.cookies[COOKIE] = saved
        self.assertEqual(retained.get("/v1/carts").status_code,401)
        retained.client.cookies[COOKIE] = a.client.cookies[COOKIE].value
        retained.now += timedelta(seconds=settings.LOGIN_SESSION_SECONDS)
        self.assertEqual(retained.get("/v1/carts").status_code,401)
        retained.now = NOW
        cleared = a.send("POST","/v1/auth/logout",{})
        self.assertEqual(cleared.status_code,200)
        self.assertEqual(int(cleared.cookies[COOKIE]["max-age"]),0)
        self.assertEqual(cleared.cookies[COOKIE]["domain"],"")
        self.assertEqual(cleared.cookies[COOKIE]["path"], "/")
        self.assertEqual(cleared.cookies[COOKIE]["samesite"], "Lax")
        self.assertTrue(cleared.cookies[COOKIE]["secure"])
        self.assertTrue(cleared.cookies[COOKIE]["httponly"])
        self.assertEqual(retained.get("/v1/carts").status_code,401)

    def test_web_csrf_and_origin_all_writes(self):
        self.assertEqual(self.a.login("+12025550152").status_code,200)
        for method,path in [
            ("POST","/v1/auth/customer/challenges"), ("POST","/v1/auth/customer/verify"),
            ("POST","/v1/carts"), ("POST","/v1/carts/cart/items"),
            ("PUT","/v1/carts/cart/items/offer"), ("DELETE","/v1/carts/cart/items/offer"),
            ("POST","/v1/quotes"), ("POST","/v1/orders"), ("POST","/v1/auth/logout"),
        ]:
            for args in [{"csrf":False},{"csrf":"x"*64},{"origin":"https://other.invalid"}]:
                with self.subTest(method=method,path=path,variant=next(iter(args))):
                    denied = self.a.send(method,path,{},**args)
                    self.assertEqual(denied.status_code,403)
                    self.assertIn(denied.json()["error"],("csrf_denied","origin_denied"))
                    self.assertNotIn("Access-Control-Allow-Origin",denied)
        self.assertEqual(self.a.get("/v1/carts").status_code,200)  # denied logout did not execute
        self.assertEqual(self.a.get("/v1/carts",HTTP_ORIGIN="https://other.invalid").status_code,403)
        self.assertEqual(self.a.get("/v1/auth/csrf",HTTP_HOST="other.invalid").status_code,404)
        self.assertEqual(self.a.client.get("/v1/auth/csrf",secure=False).status_code,404)
        no_origin = self.a.client.post("/v1/auth/logout",{},content_type="application/json",secure=True,
                                      HTTP_X_CSRFTOKEN=self.a.csrf,HTTP_REFERER="https://other.invalid/")
        self.assertEqual(no_origin.status_code,403)

    def test_web_order_scope_and_revoked_replay(self):
        a, b = self.a, Browser()
        fixture = Basket(prepare_cart=False)
        self.assertEqual(a.login("+12025550153").status_code,200)
        self.assertEqual(b.login("+12025550154").status_code,200)
        cart = a.send("POST","/v1/carts",{"siteId":str(fixture.site)}).json()
        cart_path = "/v1/carts/"+cart["cartId"]
        add = {"cartVersion":1,"offerId":str(fixture.offer),"quantity":1}
        self.assertEqual(b.get(cart_path).status_code,404)
        self.assertEqual(b.send("POST",cart_path+"/items",add).status_code,404)
        self.assertEqual(a.send("POST",cart_path+"/items",add).status_code,200)
        self.assertEqual(a.get("/v1/carts?limit=1").json()["carts"][0]["cartId"],cart["cartId"])
        self.assertEqual(b.get("/v1/carts?limit=1").json()["carts"],[])
        self.assertEqual(b.get(cart_path).status_code,404)
        request = {"cartId":cart["cartId"],"cartVersion":2,"delivery":"immediate","locality":"synthetic-ode"}
        self.assertEqual(a.send("POST","/v1/quotes",request).status_code,409)
        request.update(a.destination(fixture.site))
        self.assertEqual(b.send("POST","/v1/address-quotes",request).status_code,404)
        quote = a.send("POST","/v1/address-quotes",request).json()
        self.assertEqual(b.get("/v1/quotes/"+quote["quoteId"]).status_code,404)
        command = {"quoteId":quote["quoteId"],"cartVersion":2,"method":"cod"}
        def checkout(browser):
            return browser.send("POST","/v1/orders",command,HTTP_IDEMPOTENCY_KEY="browser-submit")
        made = checkout(a)
        self.assertEqual(made.status_code,201)
        order = "/v1/orders/"+made.json()["orderId"]
        replay = checkout(a)
        self.assertEqual((replay.status_code,replay.json()),(200,made.json()))
        self.assertEqual(a.get(order).json(),made.json())
        self.assertEqual((b.get(order).status_code,checkout(b).status_code),(404,404))
        saved = a.client.cookies[COOKIE].value
        self.assertEqual(a.send("POST","/v1/auth/logout",{}).status_code,200)
        a.csrf = a.get("/v1/auth/csrf").json()["csrfToken"]
        a.client.cookies[COOKIE] = saved
        self.assertEqual((a.get(order).status_code,checkout(a).status_code),(401,401))
        with fixture_db() as db:
            self.assertEqual(db.execute("SELECT booked FROM slot WHERE id=%s",(fixture.slot,)).fetchone()[0],1)
            self.assertEqual(db.execute("SELECT held FROM lot WHERE id=%s",(fixture.lot,)).fetchone()[0],1)
            self.assertEqual(db.execute("SELECT count(*) FROM purchase WHERE slot_id=%s",(fixture.slot,)).fetchone()[0],1)

    def test_web_order_history_is_private_stable_and_bounded(self):
        # The whole suite shares one database and the browser requires 127.0.0.1.
        # Isolate these three logins' keyed source bucket without changing any limits.
        self.enterContext(override_settings(LOCAL_LOGIN_KEY=secrets.token_hex(32)))
        path = "/v1/orders"
        a, b, clean = self.a, Browser(), Browser()
        self.assertEqual(a.get(path + "?phone=ignored").status_code, 401)
        self.assertEqual(a.login("+12025550166").status_code, 200)
        self.assertEqual(b.login("+12025550167").status_code, 200)
        self.assertEqual(a.get(path).json(), {"orders": [], "next": None})
        fixture = Basket(stock=3, prepare_cart=False)
        def purchase(client):
            command = self.prepare_checkout(client, fixture)
            result = client.send("POST", path, command, HTTP_IDEMPOTENCY_KEY=str(uuid4()))
            self.assertEqual(result.status_code, 201)
            return result.json()["orderId"]

        ids = sorted([purchase(a), purchase(a)], reverse=True)  # tied ETAs
        foreign = purchase(b)
        self.assertEqual(clean.get(path + "?after=" + ids[0]).status_code, 401)
        self.assertEqual(clean.login("+12025550166").status_code, 200)
        for query in ("limit=0", "limit=51", "limit=x", "after=", "after=bad", "limit=1&limit=2",
                      "phone=x", "orderId=" + foreign, "customerId=" + foreign):
            self.assertEqual(clean.get(path + "?" + query).status_code, 400)
        self.assertEqual(clean.get(path + "?after=" + foreign).status_code, 404)
        self.assertEqual(clean.get(path + "/" + foreign).status_code, 404)
        self.assertEqual(clean.get(path + "/" + foreign + "/destination").status_code, 404)
        self.assertEqual([o["orderId"] for o in b.get(path).json()["orders"]], [foreign])
        first = clean.get(path + "?limit=1")
        self.assertEqual(first["Cache-Control"], "no-store")
        row, = first.json()["orders"]
        self.assertEqual(set(row), {"orderId", "state", "seller", "originalTotalPaise", "originalDeliveryEstimate"})
        self.assertEqual((row["orderId"], first.json()["next"]), (ids[0], ids[0]))
        self.assertEqual(clean.send("POST", path + "/" + ids[0] + "/cancel", {"expectedVersion": 1},
                                    HTTP_IDEMPOTENCY_KEY="history-cancel").status_code, 200)
        with fixture_db() as db:
            db.execute("UPDATE offer SET unit_paise=10500 WHERE id=%s", (fixture.offer,))
            db.execute("UPDATE seller SET label='Changed' WHERE id=%s", (fixture.seller,))
        self.assertEqual(clean.get(path + "?limit=1").json()["orders"], [row | {"state": "cancelled"}])
        self.assertEqual((row["seller"], row["originalTotalPaise"]), ("Fixture ODE", 13000))
        last = clean.get(path + "?limit=1&after=" + ids[0]).json()
        self.assertIsNone(last["next"])
        self.assertEqual([o["orderId"] for o in last["orders"]], ids[1:])
        self.assertEqual(clean.get(path + "/" + ids[0]).json()["payablePaise"], 0)
        retained = self.same_session_client()
        self.assertEqual(a.send("POST", "/v1/auth/logout", {}).status_code, 200)
        self.assertEqual(retained.get(path).status_code, 401)
        self.assertEqual(clean.get(path).status_code, 200)
        clean.now += timedelta(seconds=settings.LOGIN_SESSION_SECONDS)
        self.assertEqual(clean.get(path).status_code, 401)

    def test_web_disabled_and_fixture_isolation(self):
        a = self.a
        payload = {"phone":DEMO_PHONE,"purpose":LOGIN}
        normal = a.send("POST","/v1/auth/customer/challenges",payload)
        self.assertEqual(set(normal.json()), {"challengeId","purpose"})
        with override_settings(ODE_DISPLAY_TEST_CODE=True):
            sent = a.send("POST","/v1/auth/customer/challenges",payload)
            self.assertTrue(len(sent.json().get("fictionalDemoCode","")) == 6)
            other = a.send("POST","/v1/auth/customer/challenges",{**payload,"phone":"+12025550158"})
            self.assertNotIn("fictionalDemoCode",other.json())
        for disabled in [{"ODE_DISPOSABLE":False},{"CUSTOMER_AUTH_MODE":"disabled"},{"ODE_BROWSER_DEMO":False}]:
            with override_settings(**disabled):
                self.assertEqual(a.send("POST","/v1/auth/customer/challenges",payload).status_code,404)
                self.assertEqual(a.get("/").status_code,404)
        fixture = Basket(prepare_cart=False)
        self.assertEqual(a.get("/v1/carts", **{"ode.synthetic_actor":SyntheticActor(fixture.actor)}).status_code,401)
        self.assertEqual(a.get("/v1/carts", HTTP_AUTHORIZATION="Bearer anything").status_code,401)
        self.assertEqual(a.login("+12025550155").status_code,200)
        with fixture_db() as db:
            db.execute("""UPDATE principal SET enabled=false WHERE id=(SELECT c.principal_id FROM customer c
                JOIN login_subject l ON l.customer_id=c.id WHERE l.phone_lookup=%s)""",
                       (keyed("customer-phone","+12025550155"),))
        self.assertEqual(a.get("/v1/carts").status_code,401)
        self.assertEqual(a.get("/v1/orders").status_code,401)

    def test_customer_styles_are_pinned_and_assets_are_scoped(self):
        response = self.a.get("/")
        self.assertEqual(response.status_code, 200)
        css = response.content.split(b"<style>", 1)[1].split(b"</style>", 1)[0]
        digest = base64.b64encode(hashlib.sha256(css).digest()).decode("ascii")
        policy = response["Content-Security-Policy"]
        self.assertIn(f"style-src 'sha256-{digest}'", policy)
        self.assertNotIn("unsafe-inline", policy)
        self.assertIn("default-src 'none'", policy)
        self.assertIn("script-src 'self'", policy)
        self.assertIn("frame-ancestors 'none'", policy)
        for path in ("/ui.js", "/demo.js", "/customer-words.js"):
            asset = self.a.get(path)
            self.assertEqual(asset.status_code, 200)
            self.assertIn("no-store", asset["Cache-Control"])
            self.assertNotIn("style-src", asset["Content-Security-Policy"])
        self.assertEqual(self.a.get("/workforce.js").status_code, 404)

    def test_browser_review_site_without_seed(self):
        response = self.a.get("/demo/site")
        self.assertEqual((response.status_code, response.json()), (404, {"error": "not_found"}))
        with override_settings(ODE_DEMO_SITE="demo-site"):
            self.assertEqual(self.a.get("/demo/site").json(), {"siteId": "demo-site"})

    def test_browser_review_empty_authorization(self):
        self.a.login("+12025550160")
        denied = self.a.get("/v1/carts", HTTP_AUTHORIZATION="")
        self.assertEqual((denied.status_code, denied.json()), (401, {"error": "unsupported_auth"}))
        self.assertEqual(self.a.get("/v1/carts").status_code, 200)

    def prepare_checkout(self, browser, fixture, edit=False):
        def post(path, data):
            response = browser.send("POST", path, data)
            self.assertIn(response.status_code, (200, 201))
            return response.json()
        cart = post("/v1/carts", {"siteId": str(fixture.site)})
        items = f"/v1/carts/{cart['cartId']}/items"
        cart = post(items, {"offerId": str(fixture.offer), "quantity": 1, "cartVersion": cart["cartVersion"]})
        if edit:
            item = f"{items}/{fixture.offer}"
            changed = browser.send("PUT", item, {"quantity": 2, "cartVersion": cart["cartVersion"]})
            self.assertEqual((changed.status_code, changed.json()["items"][0]["quantity"]), (200, 2))
            removed = browser.send("DELETE", item, {"cartVersion": changed.json()["cartVersion"]})
            self.assertEqual((removed.status_code, removed.json()["items"]), (200, []))
            cart = post(items, {"offerId": str(fixture.offer), "quantity": 1,
                                "cartVersion": removed.json()["cartVersion"]})
        quote = post("/v1/address-quotes", {**browser.destination(fixture.site), "cartId": cart["cartId"], "cartVersion": cart["cartVersion"],
                                   "delivery": "immediate", "locality": "synthetic-ode"})
        return {"quoteId": quote["quoteId"], "cartVersion": quote["cartVersion"], "method": "cod"}

    def assert_effects(self, fixture, count):
        with fixture_db() as db:
            effects = db.execute("""SELECT (SELECT count(*) FROM purchase WHERE slot_id=s.id),
                                      (SELECT held FROM lot WHERE id=%s),s.booked,
                                      (SELECT count(*) FROM reservation WHERE lot_id=%s)
                                    FROM slot s WHERE id=%s""", (fixture.lot, fixture.lot, fixture.slot)).fetchone()
        self.assertEqual(effects, (count, count, count, count))

    def same_session_client(self):
        # Independent CSRF-enforcing clients; do not race on a shared mutable cookie jar.
        tab = Browser()
        tab.client.cookies = deepcopy(self.a.client.cookies)
        tab.csrf = self.a.csrf
        return tab

    def submit(self, browser, command):
        return browser.send("POST", "/v1/orders", command, HTTP_IDEMPOTENCY_KEY="web-race")

    def test_browser_review_duplicate_checkout_and_disabled_replay(self):
        phone = "+12025550161"
        self.a.login(phone)
        fixture = Basket(stock=2, prepare_cart=False)
        command = self.prepare_checkout(self.a, fixture, edit=True)
        tab = self.same_session_client()
        results = race(lambda: self.submit(self.a, command), lambda: self.submit(tab, command))
        self.assertEqual(sorted(r.status_code for r in results), [200, 201])
        self.assertEqual(results[0].json(), results[1].json())
        with fixture_db() as db:
            db.execute("""UPDATE principal SET enabled=false WHERE id=(SELECT c.principal_id FROM customer c
                          JOIN login_subject l ON l.customer_id=c.id WHERE l.phone_lookup=%s)""",
                       (keyed("customer-phone", phone),))
        self.assertEqual(self.submit(tab, command).status_code, 401)
        self.assertEqual(tab.get("/v1/orders").status_code, 401)
        self.assert_effects(fixture, 1)

    def test_browser_review_logout_checkout_race(self):
        self.a.login("+12025550162")
        fixture = Basket(prepare_cart=False)
        command = self.prepare_checkout(self.a, fixture)
        tab = self.same_session_client()
        placed, logout = race(lambda: self.submit(tab, command), lambda: self.a.send("POST","/v1/auth/logout",{}))
        self.assertEqual(logout.status_code, 200)
        self.assertIn(placed.status_code, (201, 401))
        self.assertEqual(self.submit(tab, command).status_code, 401)
        self.assert_effects(fixture, int(placed.status_code == 201))

    def test_browser_review_last_unit_and_held_replay(self):
        fixture = Basket(stock=1, prepare_cart=False)
        b = Browser()
        phones = ["+12025550163", "+12025550164"]
        clients = [self.a, b]
        for client, phone in zip(clients, phones):
            self.assertEqual(client.login(phone).status_code, 200)
        commands = [self.prepare_checkout(client, fixture) for client in clients]
        results = race(lambda: self.submit(self.a, commands[0]), lambda: self.submit(b, commands[1]))
        self.assertEqual(sorted(r.status_code for r in results), [201, 409])
        winner = next(i for i,r in enumerate(results) if r.status_code == 201)
        self.assertEqual(results[1-winner].json(), {"error": "refresh_stock"})
        with fixture_db() as db:
            db.execute("UPDATE login_subject SET recovery_hold=true WHERE phone_lookup=%s",
                       (keyed("customer-phone", phones[winner]),))
        self.assertEqual(self.submit(clients[winner], commands[winner]).status_code, 401)
        self.assertEqual(clients[winner].get("/v1/orders").status_code, 401)
        self.assert_effects(fixture, 1)
