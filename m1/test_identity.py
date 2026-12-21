"""OTP and authenticated shopping checks against the disposable PostgreSQL database."""
from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from threading import Event
from time import monotonic, sleep
import secrets
import unittest
from unittest.mock import patch

from django.db import IntegrityError, ProgrammingError, connection, connections, transaction
from django.test import Client, RequestFactory, override_settings

from .fixture import Basket, NOW, fixture_db
from .identity import LOGIN, keyed, mailbox, resolve_session
from .tests import race
from .urls import LocalSessionChannel, SyntheticActor, login_challenge


class IdentityTests(unittest.TestCase):
    def setUp(self):
        self.now = NOW
        self.channel = LocalSessionChannel()
        self.client = self.browser(self.channel)

    def browser(self, channel):
        return Client(**{"ode.local_session": channel, "ode.clock": lambda: self.now})

    def send(self, phone, client=None):
        return (client or self.client).post("/v1/auth/customer/challenges", {"phone":phone,"purpose":LOGIN},
                                          content_type="application/json")

    def message(self, phone, client=None):
        sent = self.send(phone, client)
        self.assertEqual(sent.status_code, 202)
        fields = sent.json()
        self.assertEqual(set(fields), {"purpose", "challengeId"})
        return {**fields, "code": mailbox.take(phone, fields["challengeId"])}

    def verify(self, fields, client=None):
        return (client or self.client).post("/v1/auth/customer/verify", fields, content_type="application/json")

    def login(self, phone, client=None):
        r = self.verify(self.message(phone,client),client)
        self.assertEqual((r.status_code,r.json()), (200,{"authenticated":True}))

    @override_settings(LOCAL_LOGIN_KEY=secrets.token_hex(32))
    def test_delivery_timeout_after_acceptance_and_delayed_resend(self):
        phone = "+12025550184"
        deliveries = []
        def accepted(*args):
            self.assertFalse(connection.in_atomic_block)
            deliveries.append(args)
            raise TimeoutError("private provider diagnostic")

        with patch.object(mailbox, "send", side_effect=accepted):
            response = self.send(phone)
        self.assertEqual((response.status_code,response.json()), (503,{"error":"verification_unavailable"}))
        self.assertEqual(len(deliveries), 1)
        _, old, code = deliveries[0]
        replacement = self.message(phone)
        self.assertEqual(self.verify({"challengeId":str(old),"purpose":LOGIN,"code":code}).status_code,401)
        with override_settings(ODE_DISPOSABLE=False,ODE_REHEARSAL=True,CUSTOMER_AUTH_MODE="rehearsal_pipe",
                               LOGIN_DELIVERY=None):
            self.assertEqual(self.verify(replacement).status_code,404)
        self.assertEqual(self.verify(replacement).status_code,200)

    def test_identity_wrong_purpose_resend_and_expiry(self):
        phone = "+12025550111"
        old = self.message(phone)
        self.assertEqual(self.verify({**old,"purpose":"delivery"}).status_code,401)
        self.assertEqual(self.verify({**old,"code":"wrong"}).status_code,401)
        new = self.message(phone)
        self.assertEqual(self.verify(old).status_code,401)
        self.now += timedelta(seconds=120)
        self.assertEqual(self.verify(new).status_code,401)
        self.assertEqual(self.client.get("/v1/carts").status_code,401)

    @override_settings(LOGIN_MAX_ATTEMPTS=2, LOGIN_PHONE_SENDS=2)
    def test_identity_attempt_budget_survives_resend(self):
        phone = "+12025550112"
        for _ in range(2):
            fields = self.message(phone)
            wrong = "111111" if fields["code"] != "111111" else "222222"
            response = self.verify({**fields,"code":wrong})
            self.assertEqual(response.json(), {"error":"verification_failed"})
        self.assertEqual(self.verify(fields).status_code,401)
        self.assertEqual(self.send(phone).status_code,429)
        self.now += timedelta(minutes=6)
        self.login(phone)

    def test_identity_one_consumer_and_rotation(self):
        phone = "+12025550113"
        fields = self.message(phone)
        with fixture_db() as db:
            before = db.execute("SELECT (SELECT count(*) FROM principal),(SELECT count(*) FROM customer)").fetchone()
        second_channel = LocalSessionChannel()
        second = self.browser(second_channel)
        results = race(lambda:self.verify(fields),lambda:self.verify(fields,second))
        self.assertEqual(sorted(r.status_code for r in results), [200,401])
        with fixture_db() as db:
            after = db.execute("SELECT (SELECT count(*) FROM principal),(SELECT count(*) FROM customer)").fetchone()
        self.assertEqual(tuple(a-b for a,b in zip(after,before)), (1,1))
        channel, client = ((self.channel,self.client) if results[0].status_code==200 else (second_channel,second))
        previous = self.browser(LocalSessionChannel(channel.grant))
        self.login(phone,client)
        self.assertEqual(previous.get("/v1/carts").status_code,401)
        self.assertEqual(client.get("/v1/carts").status_code,200)
        self.assertEqual(self.verify(fields,client).status_code,401)
        with fixture_db() as db:
            counts = db.execute("""SELECT count(*),count(*) FILTER (WHERE s.revoked_at IS NULL)
                FROM customer_session s JOIN login_subject l ON l.customer_id=s.customer_id
                WHERE l.phone_lookup=%s""",(keyed("customer-phone",phone),)).fetchone()
        self.assertEqual(counts,(2,1))

    def test_identity_flow_ownership_replay_and_logout(self):
        phone = "+12025550114"
        self.login(phone)
        b = Basket(prepare_cart=False)
        def post(client, path, data, **extra):
            return client.post(path,data,content_type="application/json",**extra)
        cart = post(self.client,"/v1/carts",{"siteId":str(b.site)}).json()
        path = "/v1/carts/"+cart["cartId"]
        line = {"offerId":str(b.offer),"cartVersion":1,"quantity":1}
        self.assertEqual(post(self.client,path+"/items",line).status_code,200)
        request = {"cartId":cart["cartId"],"cartVersion":2,"delivery":"immediate","locality":"synthetic-ode"}
        quote = post(self.client,"/v1/quotes",request).json()
        command = {"quoteId":quote["quoteId"],"cartVersion":2,"method":"cod"}
        def order(client):
            return post(client,"/v1/orders",command,HTTP_IDEMPOTENCY_KEY="login-checkout")
        made = order(self.client)
        self.assertEqual(made.status_code,201)
        order_path = "/v1/orders/"+made.json()["orderId"]
        other = self.browser(LocalSessionChannel())
        self.login("+12025550115",other)
        for r in [other.get(path),post(other,path+"/items",line),post(other,"/v1/quotes",request),
                  other.get("/v1/quotes/"+quote["quoteId"]),other.get(order_path),order(other)]:
            self.assertEqual((r.status_code,r.json()), (404,{"error":"not_found"}))
        shared = self.browser(LocalSessionChannel())
        self.login(phone,shared)
        self.assertEqual(shared.get(order_path).json(),made.json())
        replay = order(shared)
        self.assertEqual((replay.status_code,replay.json()),(200,made.json()))
        stolen = self.browser(LocalSessionChannel(self.channel.grant))
        self.assertEqual(post(self.client,"/v1/auth/logout",{}).status_code,200)
        self.assertEqual(order(stolen).status_code,401)
        self.assertEqual(self.client.get(order_path).status_code,401)
        self.assertEqual(shared.get(order_path).status_code,200)
        with fixture_db() as db:
            self.assertEqual(db.execute("""SELECT count(*),sum(s.booked) FROM purchase p
                             JOIN slot s ON s.id=p.slot_id WHERE s.id=%s""",(b.slot,)).fetchone(),(1,1))
            self.assertEqual(db.execute("SELECT held FROM lot WHERE id=%s",(b.lot,)).fetchone()[0],1)

    def test_identity_expiry_restrictions_recovery_and_disable(self):
        phone = "+12025550116"
        self.login(phone)
        with fixture_db() as db:
            subject = db.execute("SELECT customer_id FROM login_subject WHERE phone_lookup=%s",
                                 (keyed("customer-phone",phone),)).fetchone()[0]
            db.execute("UPDATE customer SET prepaid_only=true WHERE id=%s",(subject,))
        self.now += timedelta(seconds=1800)
        self.assertEqual(self.client.get("/v1/carts").status_code,401)
        self.login(phone)
        basket = Basket(prepare_cart=False)
        cart = self.client.post("/v1/carts",{"siteId":str(basket.site)},content_type="application/json").json()
        denied = self.client.post("/v1/quotes",{"cartId":cart["cartId"],"cartVersion":1,
                    "delivery":"immediate","locality":"synthetic-ode"},content_type="application/json")
        self.assertEqual(denied.json(),{"error":"order_restricted"})
        with fixture_db() as db:
            db.execute("UPDATE login_subject SET recovery_hold=true WHERE customer_id=%s",(subject,))
        during_review = self.message(phone)
        self.assertEqual(self.verify(during_review).status_code,401)
        self.assertEqual(self.client.get("/v1/carts").status_code,401)
        with fixture_db() as db:
            db.execute("UPDATE login_subject SET recovery_hold=false WHERE customer_id=%s",(subject,))
        self.assertEqual(self.client.get("/v1/carts").status_code,401)
        self.assertEqual(self.verify(during_review).status_code,401)
        self.login(phone)
        with fixture_db() as db:
            db.execute("UPDATE principal SET enabled=false WHERE id=(SELECT principal_id FROM customer WHERE id=%s)",
                       (subject,))
        self.assertEqual(self.client.get("/v1/carts").status_code,401)

    def test_identity_fail_closed_and_no_secret_projection(self):
        phone = "+12025550117"
        for client in [Client(),Client(HTTP_ODE_LOCAL_SESSION="anything")]:
            self.assertEqual(self.send(phone,client).status_code,401)
        self.assertEqual(self.send("not-a-synthetic-phone").status_code,400)
        with override_settings(CUSTOMER_AUTH_MODE="disabled"):
            self.assertEqual(self.send(phone).status_code,404)
        with override_settings(ODE_DISPOSABLE=False):
            actor = SyntheticActor(Basket(prepare_cart=False).actor)
            self.assertEqual(Client(**{"ode.synthetic_actor":actor}).get("/v1/carts").status_code,401)
            self.assertEqual(self.send(phone).status_code,401)
        with patch.object(mailbox,"send",side_effect=RuntimeError("PRIVATE_SENTINEL")):
            denied = self.send(phone)
            self.assertEqual((denied.status_code,denied.json()),(503,{"error":"verification_unavailable"}))
        self.login(phone)
        with fixture_db() as db:
            verifier, digest = db.execute("""SELECT l.verifier,s.digest FROM login_subject l
                 JOIN customer_session s ON s.customer_id=l.customer_id WHERE l.phone_lookup=%s""",
                 (keyed("customer-phone",phone),)).fetchone()
        self.assertIsNone(verifier)
        self.assertFalse(digest == self.channel.grant.token)
        self.assertEqual(self.client.get("/v1/carts").json(),{"carts":[],"next":None})
        with override_settings(CUSTOMER_AUTH_MODE="disabled"):
            self.assertEqual(self.client.get("/v1/carts").status_code,401)
        # A normal client cannot turn transport-neutral fixture sessions into a web login.
        external = Client(HTTP_AUTHORIZATION="Bearer " + self.channel.grant.token)
        external.cookies["sessionid"] = self.channel.grant.token
        self.assertEqual(external.get("/v1/carts").status_code,401)

    @override_settings(LOGIN_SOURCE_SENDS=1, LOGIN_GLOBAL_SENDS=2)
    def test_identity_origin_and_service_budget(self):
        self.now += timedelta(days=2)
        def origin(address):
            return Client(REMOTE_ADDR=address, **{"ode.local_session":LocalSessionChannel(),
                                                  "ode.clock":lambda:self.now})
        source_a = origin("127.0.0.2")
        self.assertEqual(self.send("+12025550131",source_a).status_code,202)
        self.assertEqual(self.send("+12025550132",source_a).status_code,429)
        self.assertEqual(self.send("+12025550132",origin("127.0.0.3")).status_code,202)
        self.assertEqual(self.send("+12025550133",origin("127.0.0.4")).status_code,429)

    def checkout_request(self):
        basket = Basket(prepare_cart=False)
        def post(path, data, **extra):
            return self.client.post(path, data, content_type="application/json", **extra)
        cart = post("/v1/carts", {"siteId": str(basket.site)}).json()
        line = post(f"/v1/carts/{cart['cartId']}/items", {"offerId": str(basket.offer),
                    "cartVersion": cart["cartVersion"], "quantity": 1}).json()
        quote = post("/v1/quotes", {"cartId": cart["cartId"], "cartVersion": line["cartVersion"],
                     "locality": "synthetic-ode", "delivery": "immediate"}).json()
        def submit():
            return post("/v1/orders", {"quoteId": quote["quoteId"], "cartVersion": quote["cartVersion"],
                        "method": "cod"}, HTTP_IDEMPOTENCY_KEY="identity-review")
        return basket, submit

    def test_identity_review_disable_during_checkout(self):
        phone = "+12025550140"
        self.login(phone)
        basket, submit = self.checkout_request()
        checkout_pid, disable_pid = Queue(), Queue()
        proceed = Event()

        def pause_after_auth(token, clock):
            principal = resolve_session(token, clock)
            with connection.cursor() as cur:
                cur.execute("SELECT pg_backend_pid()")
                checkout_pid.put(cur.fetchone()[0])
            if not proceed.wait(timeout=12):
                raise RuntimeError("review test synchronization timed out")
            return principal

        def order():
            try:
                return submit()
            finally:
                connections.close_all()

        def disable():
            with fixture_db() as db:
                disable_pid.put(db.info.backend_pid)
                db.execute("""UPDATE principal SET enabled=false WHERE id=(
                    SELECT c.principal_id FROM customer c JOIN login_subject l ON c.id=l.customer_id
                    WHERE l.phone_lookup=%s)""", (keyed("customer-phone", phone),))

        with patch("m1.urls.identity.resolve_session", pause_after_auth), ThreadPoolExecutor(max_workers=2) as pool:
            pending_order = pool.submit(order)
            reader = checkout_pid.get(timeout=6)
            try:
                pending_disable = pool.submit(disable)
                writer = disable_pid.get(timeout=6)
                self.assertNotEqual(reader, writer)
                with fixture_db() as observer:
                    deadline = monotonic() + 5
                    while reader not in observer.execute("SELECT pg_blocking_pids(%s)", (writer,)).fetchone()[0]:
                        if monotonic() >= deadline:
                            self.fail("disable did not wait for the active checkout")
                        sleep(0.02)
            finally:
                proceed.set()
            self.assertEqual(pending_order.result(timeout=8).status_code, 201)
            pending_disable.result(timeout=8)
        self.assertEqual(submit().status_code, 401)
        with fixture_db() as db:
            self.assertEqual(db.execute("""SELECT count(*),sum(s.booked) FROM purchase p
                JOIN slot s ON s.id=p.slot_id WHERE s.id=%s""", (basket.slot,)).fetchone(), (1,1))
            self.assertEqual(db.execute("SELECT held FROM lot WHERE id=%s", (basket.lot,)).fetchone()[0], 1)

    def test_identity_review_wrong_guesses_and_resend_race(self):
        phone = "+12025550141"
        fields = self.message(phone)
        wrong = {**fields, "code": "123456" if fields["code"] != "123456" else "654321"}
        def guess():
            return self.verify(wrong, self.browser(LocalSessionChannel()))
        self.assertEqual([r.status_code for r in race(guess, guess)], [401,401])
        lookup = keyed("customer-phone", phone)
        with fixture_db() as db:
            self.assertEqual(db.execute("SELECT failures,customer_id FROM login_subject WHERE phone_lookup=%s",
                                        (lookup,)).fetchone(), (2,None))
        replaced, checked = race(lambda: self.send(phone, self.browser(LocalSessionChannel())),
                                 lambda: self.verify(fields))
        self.assertEqual(replaced.status_code, 202)
        self.assertIn(checked.status_code, (200,401))
        self.assertEqual(self.verify(fields).status_code,401)
        fresh = replaced.json()
        self.assertEqual(self.verify({**fresh,"code":mailbox.take(phone,fresh["challengeId"])}).status_code,200)
        with fixture_db() as db:
            counts = db.execute("""SELECT count(DISTINCT s.customer_id),count(*) FILTER (WHERE s.revoked_at IS NULL)
                FROM customer_session s JOIN login_subject l ON l.customer_id=s.customer_id
                WHERE l.phone_lookup=%s""", (lookup,)).fetchone()
            self.assertEqual(counts,(1,1))

    def test_identity_review_binding_and_final_revocation(self):
        phone = "+12025550142"
        self.login(phone)
        lookup = keyed("customer-phone",phone)
        session_digest = keyed("session",self.channel.grant.token)
        with self.assertRaises(IntegrityError) as rebind:
            with transaction.atomic(), connection.cursor() as cur:
                cur.execute("UPDATE login_subject SET customer_id=NULL WHERE phone_lookup=%s", (lookup,))
        self.assertEqual(rebind.exception.__cause__.sqlstate, "23514")
        with self.assertRaises(ProgrammingError) as privilege:
            with transaction.atomic(), connection.cursor() as cur:
                cur.execute("UPDATE login_subject SET recovery_hold=false WHERE phone_lookup=%s", (lookup,))
        self.assertEqual(privilege.exception.__cause__.sqlstate, "42501")
        for _ in range(2):
            self.assertEqual(self.client.post("/v1/auth/logout", {}, content_type="application/json").json(),
                             {"authenticated":False})
        for value in [None, self.now + timedelta(seconds=1)]:
            with self.assertRaises(IntegrityError) as revoked:
                with transaction.atomic(), connection.cursor() as cur:
                    cur.execute("UPDATE customer_session SET revoked_at=%s WHERE digest=%s", (value,session_digest))
            self.assertEqual(revoked.exception.__cause__.diag.constraint_name, "session_revocation_final")

    def test_identity_review_hold_expiry_and_disabled_code(self):
        phone = "+12025550143"
        lookup = keyed("customer-phone", phone)
        self.login(phone)
        _, submit = self.checkout_request()
        self.assertEqual(submit().status_code,201)
        before_hold = self.message(phone)
        with fixture_db() as db:
            db.execute("UPDATE login_subject SET recovery_hold=true WHERE phone_lookup=%s", (lookup,))
        self.assertEqual(submit().status_code,401)
        with fixture_db() as db:
            db.execute("UPDATE login_subject SET recovery_hold=false WHERE phone_lookup=%s", (lookup,))
        self.assertEqual(self.verify(before_hold).status_code,401)
        self.login(phone)
        self.assertEqual(submit().status_code,200)
        self.now += timedelta(minutes=31)
        self.assertEqual(submit().status_code,401)
        self.login(phone)
        self.message(phone)
        with fixture_db() as db:
            db.execute("""UPDATE principal SET enabled=false WHERE id=(SELECT c.principal_id
                FROM customer c JOIN login_subject l ON l.customer_id=c.id WHERE l.phone_lookup=%s)""",(lookup,))
            cleared = db.execute("""SELECT l.verifier IS NULL,
                NOT EXISTS (SELECT 1 FROM customer_session s WHERE s.customer_id=l.customer_id AND s.revoked_at IS NULL)
                FROM login_subject l WHERE phone_lookup=%s""",(lookup,)).fetchone()
            self.assertEqual(cleared,(True,True))
        self.assertEqual(self.verify(self.message(phone)).json(), {"error":"verification_failed"})
        with fixture_db() as db:
            self.assertTrue(db.execute("SELECT verifier IS NULL AND expires_at IS NULL FROM login_subject WHERE phone_lookup=%s",
                                       (lookup,)).fetchone()[0])

    def test_identity_review_peer_mailbox_and_failed_delivery(self):
        from uuid import uuid4
        phone = "+12025550144"
        for peer in [None, "  ", 5]:
            request = RequestFactory().post("/v1/auth/customer/challenges", {"phone":phone, "purpose":LOGIN},
                                            content_type="application/json")
            request.META["ode.local_session"] = self.channel
            if peer is None:
                request.META.pop("REMOTE_ADDR",None)
            else:
                request.META["REMOTE_ADDR"] = peer
            response = login_challenge(request)
            self.assertEqual(response.status_code,400)
            self.assertEqual(response.content,b'{"error": "invalid_request"}')
        with self.assertRaises(ValueError):
            mailbox.send("non-fixture-destination", uuid4(), "fixture-only")
        old = self.send(phone).json()
        latest = self.send(phone).json()
        with self.assertRaises(KeyError):
            mailbox.take(phone, old["challengeId"])
        code = mailbox.take(phone, latest["challengeId"])
        with patch.object(mailbox, "send", side_effect=RuntimeError("synthetic outage")):
            self.assertEqual(self.send(phone).status_code,503)
        self.assertEqual(self.verify({**latest, "code":code}).status_code,401)
        with fixture_db() as db:
            lookup = keyed("customer-phone",phone)
            self.assertEqual(db.execute("SELECT sends FROM login_budget WHERE bucket=%s",(lookup,)).fetchone()[0],3)
            self.assertIsNone(db.execute("SELECT customer_id FROM login_subject WHERE phone_lookup=%s",(lookup,)).fetchone()[0])
