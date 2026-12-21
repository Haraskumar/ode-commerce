"""Direct COD rehearsal through Django. Synthetic principals; real grants and PostgreSQL."""
import unittest
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from django.test import Client

from .fixture import Basket, NOW, fixture_db, insert
from .identity import LOGIN, mailbox
from .packing_fixture import checked, post, staff
from .partner_fixture import PartnerJourney
from .urls import LocalSessionChannel
from .vendor_fixture import Shop

REPORT = "/v1/staff/delivery/daily-cod"


class IntakeTests(unittest.TestCase):
    def test_intake_lock_order_replay_and_isolation(self):
        from . import intake
        from .lock_fixture import observe_overlap
        from psycopg import errors

        with fixture_db() as db:
            actor = db.execute("SELECT principal_id FROM workforce_account WHERE is_owner").fetchone()
            if not actor:
                actor = (insert(db,"principal",enabled=True),)
                db.execute("INSERT INTO workforce_account(principal_id,login,is_owner) VALUES (%s,'shiftowner',true)",actor)
            with self.assertRaises(errors.InsufficientPrivilege), db.transaction():
                db.execute("SET LOCAL ROLE ode_checkout")
                db.execute("SELECT * FROM ode_setup.intake_event")

        def pause():
            with fixture_db() as db:
                return intake.record(db.cursor(),actor[0],basket.site,True,0,"site_check")

        basket = Basket()
        blocked, response = observe_overlap(self,intake,"lock",pause,basket.post)
        self.assertTrue(blocked["paused"])
        self.assertEqual(checked(response,409)["error"],"intake_paused")
        with fixture_db() as db:
            self.assertEqual(db.execute("SELECT booked FROM slot WHERE id=%s",(basket.slot,)).fetchone(),(0,))
            self.assertEqual(db.execute("SELECT held FROM lot WHERE id=%s",(basket.lot,)).fetchone(),(0,))
        other = Basket()
        _, manager = staff(other,"manager")
        statuses = checked(manager.get("/v1/staff/intake"),200)["sites"]
        self.assertEqual(statuses,[{"siteId":str(other.site),"paused":False,"version":0}])
        basket = other
        response, paused = observe_overlap(self,intake,"lock",basket.post,pause)
        receipt = checked(response,201)
        self.assertTrue(paused["paused"])
        self.assertEqual(checked(basket.post(),200),receipt)
        self.assertEqual(checked(basket.post(cartVersion=3),409)["error"],"key_conflict")
        checked(basket.post("fresh"),409)
        with fixture_db() as db:
            self.assertEqual(db.execute("SELECT booked FROM slot WHERE id=%s",(basket.slot,)).fetchone(),(1,))
            self.assertEqual(db.execute("SELECT held FROM lot WHERE id=%s",(basket.lot,)).fetchone(),(1,))


class PilotTests(unittest.TestCase):
    def setUp(self):
        self.j = j = PartnerJourney()
        self.other = Shop(label="Second shop")
        with fixture_db() as db:
            db.execute("INSERT INTO partner_site VALUES (%s,%s,true,12,4)", (j.site.site, self.other.seller))
            db.execute("UPDATE product SET label='Rice' WHERE id=(SELECT product_id FROM sku WHERE id=%s)",
                       (j.shop.sku,))
            db.execute("UPDATE offer SET unit_paise=4000 WHERE id=%s", (j.shop.offer,))
            db.execute("UPDATE partner_verified_stock SET units=2 WHERE offer_id=%s", (j.shop.offer,))
            sku = insert(db, "sku", product_id=insert(db, "product", label="Dal"), pack="1", requires_expiry=False)
            self.dal = insert(db, "offer", sku_id=sku, seller_id=j.shop.seller, unit_paise=3000, eligible=True)
            db.execute("INSERT INTO partner_verified_stock VALUES (%s,1)", (self.dal,))
        checked(j.shop.report(0, 2), 200)
        checked(j.shop.report(0, 1, "dal", offer=self.dal), 200)
        self.manager = staff(j.site, "manager")[1]
        rider_id, self.rider = staff(j.site, "rider")
        self.rider_id = str(rider_id)
        self.items = [{"offerId":str(j.shop.offer), "quantity":2}, {"offerId":str(self.dal), "quantity":1}]

    def checkout(self):
        j = self.j
        cart = checked(j.add(j.buyer, j.cart(j.buyer), qty=2), 200)
        cart = checked(j.add(j.buyer, cart, offer=self.dal), 200)
        quote = checked(j.quote(j.buyer, cart), 201)
        key = str(uuid4())
        receipt = checked(j.submit(j.buyer, quote, key), 201)
        # Treat the first reply as lost; recover the exact original order.
        self.assertEqual(checked(j.submit(j.buyer, quote, key), 200), receipt)
        self.assertEqual((receipt["feePaise"], receipt["payablePaise"]), (1000, 12000))
        return receipt["orderId"]

    def send(self, client, path, status=200, **fields):
        key = str(uuid4())
        body = {"expectedVersion":self.version, **fields}
        result = checked(post(client, path, body, key), status)
        self.assertEqual(checked(post(client, path, body, key), status), result)
        self.version = result["version"]
        return result

    def observe(self, state, free, holder=None, collected=0, received=0):
        customer = checked(self.j.buyer.get("/v1/orders/" + self.order), 200)
        self.assertEqual((customer["state"], customer.get("outstandingPaise", customer["payablePaise"])),
                         (state, 12000 - collected))
        with fixture_db() as db:
            stock = dict(db.execute("SELECT offer_id,units FROM partner_free_stock WHERE offer_id=ANY(%s)",
                                    ([self.j.shop.offer, self.dal],)))
            self.assertEqual((stock[self.j.shop.offer], stock[self.dal]), free)
            facts = db.execute("""SELECT t.holder_id::text,
                (SELECT coalesce(sum(amount_paise),0) FROM cod_collection WHERE order_id=p.id),
                (SELECT coalesce(sum(actual_paise),0) FROM cash_ack a JOIN cod_collection c
                 ON a.collection_ref=c.ref WHERE c.order_id=p.id)
                FROM purchase p LEFT JOIN delivery_task t ON t.order_id=p.id WHERE p.id=%s""",
                (self.order,)).fetchone()
            self.assertEqual(facts, (holder, collected, received))

    def test_direct_rehearsal(self):
        j = self.j
        j.buyer = Client(REMOTE_ADDR="127.0.0.89", **{"ode.local_session":LocalSessionChannel(), "ode.clock":lambda:NOW})
        # This scenario needs both active COD slots; don't share a packing-test identity.
        phone = "+12025550145"
        challenge = checked(post(j.buyer, "/v1/auth/customer/challenges", {"phone":phone, "purpose":LOGIN}), 202)
        checked(post(j.buyer, "/v1/auth/customer/verify",
                     {**challenge, "code":mailbox.take(phone, challenge["challengeId"])}), 200)
        self.order = order = self.checkout()
        self.observe("received", (2, 1))
        competing = self.checkout()
        self.assertEqual(checked(self.other.client.get("/v1/vendor/requests"), 200)["requests"], [])
        checked(j.reply(order, shop=self.other), 404)
        self.version = checked(j.reply(order), 200)["version"]
        self.observe("confirmed", (0, 0))
        self.assertEqual(checked(j.reply(competing), 409)["partnerState"], "stock_shortage")
        self.assertTrue(checked(j.buyer.get("/v1/orders/" + competing), 200)["onHold"])
        case, = checked(self.manager.get("/v1/staff/partner-exceptions"), 200)["requests"]
        self.assertEqual((case["orderId"], case["partnerState"]), (competing, "stock_shortage"))
        self.assertTrue(case["decidedAt"])
        self.assertEqual(case["elapsedSeconds"], 0)
        self.assertEqual(self.daily()["totals"]["duePaise"], 24000)
        checked(post(j.buyer, "/v1/orders/" + competing + "/cancel", {"expectedVersion":2}), 200)
        self.assertEqual(checked(self.manager.get("/v1/staff/partner-exceptions"), 200)["requests"], [])
        orders, task = self.pickup()
        self.finish_delivery(orders, task)

    def pickup(self):
        j, order = self.j, self.order
        shop = "/v1/vendor/requests/" + order
        orders = "/v1/staff/delivery/orders/" + order
        task = "/v1/staff/delivery/tasks/" + order
        self.send(j.shop.client, shop + "/ready", packedAndChecked=True, items=self.items)
        self.observe("packed", (0, 0))
        self.send(self.manager, orders + "/assign", riderId=self.rider_id)
        self.observe("packed", (0, 0))
        self.send(j.shop.client, shop + "/collection", items=self.items, handedOver=True, riderId=self.rider_id)
        self.observe("packed", (0, 0))
        self.send(self.rider, task + "/shop-pickup", items=self.items, received=True)
        self.observe("dispatched", (0, 0), self.rider_id)
        return orders, task

    def finish_delivery(self, orders, task):
        j, order = self.j, self.order
        proof = checked(j.buyer.get("/v1/orders/" + order + "/delivery-code"), 200)
        fields = {key:proof[key] for key in ("proofId", "code")}
        self.assertEqual(self.send(self.rider, task + "/deliver", 409, **fields)["error"], "payment_due")
        self.observe("dispatched", (0, 0), self.rider_id)
        ref = str(uuid4())
        self.send(self.rider, task + "/collect", amountPaise=12000, collectionRef=ref)
        self.observe("dispatched", (0, 0), self.rider_id, 12000)
        self.send(self.rider, task + "/fail", reason="customer_unavailable")
        self.observe("dispatched", (0, 0), self.rider_id, 12000)
        failed, = self.daily()["orders"]
        self.assertEqual((failed["task"], failed["duePaise"], failed["collections"][0]["receipts"]), ("failed", 0, []))
        self.send(self.manager, orders + "/reattempt")
        self.observe("dispatched", (0, 0), self.rider_id, 12000)
        self.send(self.rider, task + "/deliver", **fields)
        self.observe("delivered", (0, 0), collected=12000)
        self.assertEqual(checked(self.manager.get("/v1/staff/direct-followup",
            **{"ode.clock":lambda:NOW+timedelta(hours=1)}), 200)["cases"], [])
        self.send(self.manager, orders + "/handover", actualPaise=10000, collectionRef=ref, handoverRef=str(uuid4()))
        self.observe("delivered", (0, 0), collected=12000, received=10000)
        entry, = checked(self.manager.get(orders + "/cash"), 200)["collections"]
        self.assertEqual((entry["heldPaise"], entry["riderId"]), (2000, self.rider_id))
        report = self.daily()
        self.assertEqual(report["totals"], {"openingPaise":0, "collectedPaise":12000, "acknowledgedPaise":10000,
            "closingPaise":2000, "heldPaise":2000, "overagePaise":0, "billedPaise":12000, "duePaise":0})
        self.assertEqual(report["orders"][0]["collections"][0]["collectionRef"], ref)
        self.assertEqual(self.daily(NOW+timedelta(days=1))["totals"]["openingPaise"], 2000)
        self.manager.defaults["ode.clock"] = lambda:NOW+timedelta(days=1)
        self.send(self.manager, orders + "/handover", actualPaise=2000, collectionRef=ref, handoverRef=str(uuid4()))
        self.assertEqual(self.daily(NOW+timedelta(days=1))["totals"]["heldPaise"], 0)
        self.assertEqual(self.daily(NOW+timedelta(days=2))["orders"], [])

    def daily(self, at=NOW):
        # Exercise a UTC server clock. Independently reconstruct movements from
        # the two raw tables, not the report join or a sum over handover rows.
        response = self.manager.get(REPORT, **{"ode.clock":lambda:at.astimezone(timezone.utc)})
        report = checked(response, 200)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual((report["businessDate"], report["timeZone"]), (at.date().isoformat(), "Asia/Kolkata"))
        start = at.replace(hour=0, minute=0, second=0, microsecond=0)
        with fixture_db() as db:
            records = db.execute("""SELECT c.ref,c.amount_paise,c.collected_at FROM cod_collection c
                JOIN purchase p ON p.id=c.order_id JOIN quote q ON q.id=p.quote_id
                WHERE q.site_id=%s AND c.collected_at<=%s""", (self.j.site.site, at)).fetchall()
            receipts = db.execute("""SELECT collection_ref,actual_paise,received_at FROM cash_ack
                WHERE collection_ref=ANY(%s::uuid[]) AND received_at<=%s""", ([c[0] for c in records], at)).fetchall()
        opening = sum(n for _, n, when in records if when < start) - sum(n for _, n, when in receipts if when < start)
        collected = sum(n for _, n, when in records if when >= start)
        received = sum(n for _, n, when in receipts if when >= start)
        differences = [n-sum(amount for ref, amount, _ in receipts if ref == key) for key, n, _ in records]
        totals = report["totals"]
        self.assertEqual((totals["openingPaise"], totals["collectedPaise"], totals["acknowledgedPaise"],
                          totals["closingPaise"], totals["heldPaise"], totals["overagePaise"]),
                         (opening, collected, received, opening+collected-received,
                          sum(max(0,n) for n in differences), sum(max(0,-n) for n in differences)))
        for rider in report["riders"]:
            self.assertEqual(rider["openingPaise"] + rider["collectedPaise"] - rider["acknowledgedPaise"],
                             rider["closingPaise"])
        return report

    def test_daily_empty_isolation_and_cancellation(self):
        self.assertFalse(any(self.daily()["totals"].values()))
        order = self.checkout()
        self.assertEqual(self.daily()["orders"][0]["collections"], [])
        self.assertEqual(checked(staff(Basket(), "manager")[1].get(REPORT), 200)["orders"], [])
        for client in (self.j.shop.client, self.other.client, self.rider):
            checked(client.get(REPORT), 403)
        checked(self.j.buyer.get(REPORT), 401)
        checked(self.manager.get(REPORT, {"siteId":str(self.j.site.site)}), 400)
        checked(post(self.manager, REPORT, {}), 405)
        checked(post(self.j.buyer, "/v1/orders/" + order + "/cancel", {"expectedVersion":1}), 200)
        self.assertFalse(any(self.daily()["totals"].values()))

    def test_daily_midnight_reassignment_and_non_netting(self):
        self.order = self.checkout()
        self.version = checked(self.j.reply(self.order), 200)["version"]
        orders, task = self.pickup()
        midnight = NOW.replace(hour=0) + timedelta(days=1)
        when = midnight - timedelta(microseconds=1)
        other_id, other = staff(self.j.site, "rider")
        for client in (self.manager, self.rider, other):
            client.defaults["ode.clock"] = lambda:when
        first, second = str(uuid4()), str(uuid4())
        self.send(self.rider, task + "/collect", amountPaise=8000, collectionRef=first)
        self.send(self.manager, orders + "/handover", actualPaise=3000, collectionRef=first, handoverRef=str(uuid4()))
        self.send(self.manager, orders + "/assign", riderId=str(other_id))
        self.assertEqual(self.daily(when)["riders"][0]["riderId"], self.rider_id)
        self.send(other, task + "/pickup", fromRiderId=self.rider_id, received=True)
        self.assertEqual(self.daily(when)["totals"]["duePaise"], 4000)
        when = midnight
        self.send(other, task + "/collect", amountPaise=4000, collectionRef=second)
        self.send(self.manager, orders + "/handover", actualPaise=0, collectionRef=first, handoverRef=str(uuid4()))
        self.send(self.manager, orders + "/handover", actualPaise=4000, collectionRef=first, handoverRef=str(uuid4()))
        self.send(self.manager, orders + "/handover", actualPaise=5000, collectionRef=second, handoverRef=str(uuid4()))
        report = self.daily(when)
        self.assertEqual(self.daily(when), report)
        self.assertEqual(report["totals"], {"billedPaise":12000, "duePaise":0, "openingPaise":5000,
            "collectedPaise":4000, "acknowledgedPaise":9000, "closingPaise":0, "heldPaise":1000, "overagePaise":1000})
        self.assertEqual({r["riderId"]:r["closingPaise"] for r in report["riders"]},
                         {self.rider_id:1000, str(other_id):-1000})
        trace, = report["orders"]
        self.assertEqual(set(trace), {"orderId","siteId","state","task","billedPaise","duePaise","collections"})
        self.assertEqual(len(trace["collections"]), 2)
        self.assertCountEqual([r["actualPaise"] for r in trace["collections"][0]["receipts"]], [0, 3000, 4000])
        self.assertEqual(self.daily(when+timedelta(days=1))["totals"]["heldPaise"], 1000)
        foreign = checked(staff(Basket(), "manager")[1].get(REPORT, **{"ode.clock":lambda:when}), 200)
        self.assertEqual((foreign["orders"], foreign["riders"]), ([], []))
        self.assertFalse(any(foreign["totals"].values()))

    def test_unanswered_boundary_and_resolution(self):
        path = "/v1/staff/partner-exceptions"
        order = self.checkout()
        request, = checked(self.j.shop.client.get("/v1/vendor/requests"), 200)["requests"]
        deadline = datetime.fromisoformat(request["respondBy"])

        def exceptions(at, client=self.manager):
            return checked(client.get(path, **{"ode.clock":lambda:at}), 200)["requests"]

        self.assertEqual(exceptions(deadline-timedelta(microseconds=1)), [])
        case, = exceptions(deadline)
        self.assertEqual((case["orderId"], case["partnerState"], case["decidedAt"], case["elapsedSeconds"]),
                         (order, "late", None, 0))
        self.assertEqual(exceptions(deadline+timedelta(minutes=2)), [case | {"elapsedSeconds":120}])
        self.assertEqual(exceptions(deadline, staff(Basket(prepare_cart=False), "manager")[1]), [])
        checked(self.other.client.get(path), 403)
        with fixture_db() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM partner_decision WHERE order_id=%s", (order,)).fetchone())
        self.j.shop.client.defaults["ode.clock"] = lambda:deadline
        self.assertEqual(checked(self.j.reply(order), 409)["partnerState"], "late")
        self.assertTrue(exceptions(deadline)[0]["decidedAt"])
        self.j.buyer.defaults["ode.clock"] = lambda:deadline
        checked(post(self.j.buyer, "/v1/orders/" + order + "/cancel", {"expectedVersion":2}), 200)
        self.assertEqual(exceptions(deadline), [])

    def test_pickup_estimate_and_current_holder(self):
        path = "/v1/staff/direct-followup"
        self.order = self.checkout()
        accepted = checked(self.j.reply(self.order), 200)
        eta = datetime.fromisoformat(accepted["deliveryEstimate"])
        self.version = accepted["version"]
        orders, task = self.pickup()
        self.assertEqual(checked(self.manager.get(path, **{"ode.clock":lambda:eta-timedelta(microseconds=1)}),
                                 200)["cases"], [])
        self.manager.defaults["ode.clock"] = lambda:eta
        case, = checked(self.manager.get(path), 200)["cases"]
        self.assertEqual((case["kind"], case["elapsedSeconds"], case["reason"]), ("estimate_passed", 0, None))
        self.assertEqual(checked(staff(Basket(prepare_cart=False), "manager")[1].get(
            path, **{"ode.clock":lambda:eta}), 200)["cases"], [])
        self.rider.defaults["ode.clock"] = lambda:eta
        self.send(self.rider, task + "/fail", reason="customer_unavailable")
        failed, = checked(self.manager.get(path), 200)["cases"]
        self.assertEqual(failed["kind"], "failed_delivery")
        other_id, _ = staff(self.j.site, "rider")
        self.send(self.manager, orders + "/assign", riderId=str(other_id))
        case, = checked(self.manager.get(path), 200)["cases"]
        self.assertEqual((case["assignedRiderId"], case["recordedHolderId"], case["kind"]),
                         (str(other_id), self.rider_id, "estimate_passed"))
        checked(self.rider.get(task), 404)
