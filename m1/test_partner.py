"""Exercise the public customer and private shop APIs on real PostgreSQL transactions."""
import unittest
from copy import copy
from uuid import uuid4
from datetime import timedelta

from django.db import DatabaseError, IntegrityError, ProgrammingError, connection, transaction
from django.test import Client

from . import partner
from .fixture import Basket, NOW, fixture_db
from .lock_fixture import observe_overlap
from .packing_fixture import checked, post, staff
from .partner_fixture import PartnerJourney
from .urls import SyntheticStaff
from .vendor_fixture import Shop


class PartnerTests(unittest.TestCase):
    def setUp(self):
        self.j = PartnerJourney()
        self.shop = self.j.shop
        self.buyer = self.j.buyer

    def report(self, version=0, qty=1):
        checked(self.shop.report(version, qty, f"report-{version}"), 200)

    def test_service_and_availability(self):
        j = self.j
        other = Basket(prepare_cart=False)
        cart = j.cart(self.buyer)
        self.assertEqual(checked(j.browse(),200)["items"], [])
        checked(j.add(self.buyer,cart),409)
        self.report(0,0)
        checked(j.add(self.buyer,cart),409)
        self.report(1,1)
        item, = checked(j.browse(),200)["items"]
        self.assertEqual((item["offerId"],item["prepEstimateMinutes"],item["availability"]),
                         (str(self.shop.offer),12,"provisional"))
        self.assertEqual(checked(j.browse(lang="hi"),200)["items"][0]["notice"],partner.DELAY_NOTICES["hi"])
        self.assertEqual(checked(j.browse(siteId=other.site),200)["items"], [])
        other_cart = checked(post(self.buyer,"/v1/carts",{"siteId":str(other.site)}),201)
        checked(j.add(self.buyer,other_cart),404)
        cart = checked(j.add(self.buyer,cart),200)
        quote = checked(j.quote(self.buyer,cart),201)
        with fixture_db() as db:
            db.execute("UPDATE partner_site SET active=false WHERE seller_id=%s", (self.shop.seller,))
        self.assertEqual(checked(j.browse(),200)["items"], [])
        checked(j.quote(self.buyer,cart),409)
        checked(j.submit(self.buyer,quote,"stale"),409)
        line, = checked(self.buyer.get(f"/v1/carts/{cart['cartId']}"),200)["items"]
        self.assertIn("unavailable_quantity",line["warnings"])

    def test_basket_boundaries(self):
        j = self.j
        self.report(0,3)
        cart = j.cart(self.buyer)
        checked(j.add(self.buyer,cart,qty=2),409)
        partner_cart = checked(j.add(self.buyer,cart),200)
        self.assertEqual(partner_cart["items"][0]["current"]["prepEstimateMinutes"],12)
        checked(j.add(self.buyer,partner_cart,offer=j.site.offer),409)
        second = Shop()
        with fixture_db() as db:
            db.execute("INSERT INTO partner_site VALUES (%s,%s,true,12,4)",(j.site.site,second.seller))
        checked(second.report(0,1),200)
        checked(j.add(self.buyer,partner_cart,offer=second.offer),409)
        own_cart = checked(j.add(self.buyer,j.cart(self.buyer),offer=j.site.offer),200)
        checked(j.add(self.buyer,own_cart),409)

    def test_snapshot_checkout_and_authorized_replay(self):
        j = self.j
        self.report()
        quote, receipt = j.order(self.buyer)
        order = receipt["orderId"]
        self.assertEqual((quote["items"][0]["sellerId"], quote["goodsPaise"], quote["feePaise"],
                          receipt["payablePaise"],receipt["state"],receipt["partnerState"]),
                         (str(self.shop.seller),7500,2000,9500,"received","pending"))
        with fixture_db() as db:
            self.assertEqual(db.execute("SELECT units FROM partner_free_stock WHERE offer_id=%s",
                                        (self.shop.offer,)).fetchone(), (1,))
            db.execute("UPDATE offer SET unit_paise=10000 WHERE id=%s",(self.shop.offer,))
        other = Shop()
        self.assertEqual(checked(other.client.get("/v1/vendor/requests"),200)["requests"],[])
        checked(j.reply(order,shop=other),404)
        checked(Client().get("/v1/vendor/requests",HTTP_X_VENDOR_ID=str(self.shop.actor)),401)
        request, = checked(self.shop.client.get("/v1/vendor/requests"),200)["requests"]
        self.assertEqual(set(request),{"orderId","offerId","sellerId","seller","name","pack","unitPaise",
                                       "quantity","version","partnerState","respondBy"})
        self.assertEqual(request["unitPaise"],7500)
        checked(j.reply(order,version=2),409)
        accepted = checked(j.reply(order),200)
        self.assertEqual(accepted,checked(j.reply(order),200))
        checked(j.reply(order,minutes=8),409)
        checked(j.reply(order,op="decline",version=2,key="other"),409)
        self.assertEqual(checked(j.submit(self.buyer,quote,quote["quoteId"]),200),receipt)
        detail = checked(self.buyer.get("/v1/orders/"+order),200)
        self.assertEqual((detail["originalDeliveryEstimate"],detail["deliveryEstimate"],detail["state"]),
                         (receipt["deliveryEstimate"],accepted["deliveryEstimate"],"confirmed"))
        with fixture_db() as db:
            db.execute("UPDATE vendor_grant SET ended_at=now() WHERE id=%s",(self.shop.grant,))
        checked(j.reply(order),403)

    def test_decline_hold_and_scoped_followup(self):
        j = self.j
        self.report()
        _, receipt = j.order(self.buyer)
        order = receipt["orderId"]
        held = checked(j.reply(order,op="decline"),200)
        self.assertTrue(held["onHold"])
        self.assertEqual(held,checked(j.reply(order,op="decline"),200))
        detail = checked(self.buyer.get("/v1/orders/"+order,{"lang":"gu"}),200)
        self.assertEqual((detail["payment"],detail["payablePaise"],detail["notice"]),
                         ("due",9500,partner.HOLD_NOTICE["gu"]))
        manager = staff(j.site,"manager")[1]
        stranger = staff(Basket(prepare_cart=False),"manager")[1]
        self.assertEqual(checked(manager.get("/v1/staff/partner-exceptions"),200)["requests"][0]["orderId"],order)
        self.assertEqual(checked(stranger.get("/v1/staff/partner-exceptions"),200)["requests"],[])
        checked(manager.get("/v1/staff/packing/orders/"+order),404)
        checked(self.shop.client.get("/v1/staff/partner-exceptions"),403)
        checked(post(self.buyer,"/v1/orders/"+order+"/cancel",{"expectedVersion":2}),200)
        self.assertEqual(checked(self.buyer.get("/v1/orders/"+order),200)["payablePaise"],0)

    def test_overlapping_last_verified_unit(self):
        j = self.j
        self.report()
        _, one = j.order(self.buyer)
        _, two = j.order(j.customer(Basket(prepare_cart=False)))
        a,b = observe_overlap(self,partner,"lock_supply",lambda:j.reply(one["orderId"]),
                              lambda:j.reply(two["orderId"]))
        self.assertEqual((checked(a,200)["partnerState"],checked(b,409)["partnerState"]),
                         ("accepted","stock_shortage"))
        self.assertTrue(checked(j.reply(two["orderId"]),409)["onHold"])
        self.assertEqual(checked(j.browse(),200)["items"],[])
        checked(post(self.buyer,"/v1/orders/"+one["orderId"]+"/cancel",{"expectedVersion":2}),200)
        checked(j.reply(one["orderId"]),409)
        with fixture_db() as db:
            self.assertEqual(db.execute("SELECT units FROM partner_free_stock WHERE offer_id=%s",
                                        (self.shop.offer,)).fetchone(),(1,))

    def test_checkout_rechecks_price_stock_and_route_before_writing(self):
        j = self.j
        self.report()
        cart = checked(j.add(self.buyer,j.cart(self.buyer)),200)
        quote = checked(j.quote(self.buyer,cart),201)
        self.report(1,0)
        checked(j.submit(self.buyer,quote,"buy"),409)
        self.report(2,1)
        with fixture_db() as db:
            db.execute("UPDATE offer SET unit_paise=9900 WHERE id=%s",(self.shop.offer,))
        checked(j.submit(self.buyer,quote,"buy"),409)
        with fixture_db() as db:
            self.assertEqual(db.execute("SELECT booked FROM slot WHERE id=%s",(j.site.slot,)).fetchone(),(0,))
            self.assertEqual(db.execute("SELECT count(*) FROM partner_request WHERE site_id=%s",
                                        (j.site.site,)).fetchone(),(0,))
        fresh = checked(j.quote(self.buyer,cart),201)
        self.assertEqual((fresh["goodsPaise"],fresh["feePaise"]),(9900,1000))
        with fixture_db() as db:
            db.execute("UPDATE partner_site SET prep_minutes=30 WHERE site_id=%s",(j.site.site,))
        checked(j.submit(self.buyer,fresh,"buy"),409)

    def test_verified_balance_correction_waits_for_accept(self):
        j = self.j
        self.report()
        _, receipt = j.order(j.buyer)

        def correct_count():
            with fixture_db() as db:
                db.execute("UPDATE partner_verified_stock SET units=1 WHERE offer_id=%s",(self.shop.offer,))

        accepted, _ = observe_overlap(self,partner,"lock_supply",lambda:j.reply(receipt["orderId"]),correct_count)
        checked(accepted,200)
        self.assertEqual(checked(j.browse(),200)["items"],[])

    def test_duplicate_accept_and_racing_cancellation(self):
        j = self.j
        self.report()
        _, receipt = j.order(self.buyer)
        order = receipt["orderId"]
        a,b = observe_overlap(self,partner,"lock_supply",lambda:j.reply(order),lambda:j.reply(order))
        self.assertEqual(checked(a,200),checked(b,200))
        checked(post(self.buyer,"/v1/orders/"+order+"/cancel",{"expectedVersion":2}),200)
        _, receipt = j.order(self.buyer)
        order = receipt["orderId"]
        a,b = observe_overlap(self,partner,"lock_supply",lambda:j.reply(order),
                              lambda:post(self.buyer,"/v1/orders/"+order+"/cancel",{"expectedVersion":1}))
        checked(a,200)
        checked(b,409)
        checked(post(self.buyer,"/v1/orders/"+order+"/cancel",{"expectedVersion":2}),200)
        checked(j.reply(order),409)

    def test_review_quantity_writes(self):
        j = self.j
        self.report()
        cart = checked(j.add(self.buyer,j.cart(self.buyer)),200)
        for sql in ("UPDATE cart_item SET qty=2 WHERE cart_id=%s AND offer_id=%s",
                    """INSERT INTO cart_item(cart_id,offer_id,qty) VALUES (%s,%s,1)
                       ON CONFLICT(cart_id,offer_id) DO UPDATE SET qty=2"""):
            with self.assertRaises(IntegrityError), transaction.atomic(), connection.cursor() as cur:
                cur.execute(sql,(cart["cartId"],self.shop.offer))
        self.assertEqual(checked(j.quote(self.buyer,cart),201)["items"][0]["quantity"],1)

    def test_review_two_sites_same_zone_one_unit(self):
        j = self.j
        other = copy(j)
        other.site = copy(j.site)
        with fixture_db() as db:
            other.site.site = db.execute("INSERT INTO site(zone_id,seller_id) VALUES (%s,%s) RETURNING id",
                                         (j.site.zone,j.site.seller)).fetchone()[0]
        self.report()
        self.assertEqual(checked(other.browse(),200)["items"],[])
        buyer = other.customer(Basket(prepare_cart=False))
        checked(other.add(buyer,other.cart(buyer)),404)
        with fixture_db() as db:
            db.execute("INSERT INTO partner_site VALUES (%s,%s,true,12,4)",(other.site.site,self.shop.seller))
        _, a = j.order(self.buyer)
        _, b = other.order(buyer)
        win, lose = observe_overlap(self,partner,"lock_supply",lambda:j.reply(a["orderId"]),
                                    lambda:other.reply(b["orderId"]))
        self.assertEqual(checked(win,200)["partnerState"],"accepted")
        self.assertEqual(checked(lose,409)["partnerState"],"stock_shortage")

    def test_review_withdrawal_and_window(self):
        for sql, reason in (("UPDATE partner_site SET active=false WHERE seller_id=%s","service_withdrawn"),
                            ("UPDATE offer SET listed=false WHERE seller_id=%s","offer_unlisted"),
                            ("UPDATE zone SET active=false WHERE id=%s","service_withdrawn"),
                            ("report-zero",None), (None,None)):
            j = PartnerJourney()
            checked(j.shop.report(0,1),200)
            _, receipt = j.order(j.buyer)
            if sql=="report-zero":
                checked(j.shop.report(1,0,"sold-out"),200)
            elif sql:
                with fixture_db() as db:
                    db.execute(sql,(j.site.zone if "UPDATE zone" in sql else j.shop.seller,))
            decision = checked(j.reply(receipt["orderId"],minutes=120),409)
            self.assertEqual(decision["partnerState"],"stock_shortage" if sql else "window_unavailable")
            manager = staff(j.site,"manager")[1]
            case, = checked(manager.get("/v1/staff/partner-exceptions"),200)["requests"]
            self.assertEqual(case.get("holdDetail"),reason)
            checked(manager.get("/v1/vendor/requests"),403)
            checked(post(manager,"/v1/vendor/requests/"+receipt["orderId"]+"/decline",{"expectedVersion":1}),403)
            packer = staff(j.site,"packer")[1]
            checked(packer.get("/v1/vendor/requests"),403)
            checked(post(packer,"/v1/vendor/requests/"+receipt["orderId"]+"/decline",{"expectedVersion":1}),403)

    def test_review_database_write_boundary(self):
        for table in ("partner_site","partner_verified_stock","partner_request","partner_decision"):
            column = {"partner_site":"active","partner_verified_stock":"units",
                      "partner_request":"respond_by","partner_decision":"outcome"}[table]
            for sql in (f"UPDATE {table} SET {column}={column} WHERE false",f"DELETE FROM {table} WHERE false"):
                with self.assertRaises(ProgrammingError) as failure, transaction.atomic(), connection.cursor() as cur:
                    cur.execute(sql)
                self.assertEqual(failure.exception.__cause__.sqlstate,"42501")
            if table in ("partner_site","partner_verified_stock"):
                with self.assertRaises(ProgrammingError), transaction.atomic(), connection.cursor() as cur:
                    cur.execute(f"INSERT INTO {table} DEFAULT VALUES")
        with self.assertRaises(IntegrityError), transaction.atomic(), connection.cursor() as cur:
            cur.execute("INSERT INTO partner_request(order_id) VALUES (%s)",(uuid4(),))
        with self.assertRaises(DatabaseError) as error, transaction.atomic(), connection.cursor() as cur:
            cur.execute("INSERT INTO partner_decision(order_id) VALUES (%s)",(uuid4(),))
        self.assertEqual(error.exception.__cause__.sqlstate,"P0002")

    def test_expiry_and_unverified_stock(self):
        j = self.j
        self.report()
        _, first = j.order(self.buyer)
        self.shop.client = Client(**{"ode.staff_actor":SyntheticStaff(self.shop.actor),
                                     "ode.clock":lambda:NOW+timedelta(minutes=4)})
        self.assertEqual(checked(self.buyer.get("/v1/orders/"+first["orderId"],
                                    **{"ode.clock":lambda:NOW+timedelta(minutes=4)}),200)["partnerState"],"late")
        self.assertEqual(checked(j.reply(first["orderId"]),409)["partnerState"],"late")
        with fixture_db() as db:
            db.execute("DELETE FROM partner_verified_stock WHERE offer_id=%s",(self.shop.offer,))
        self.shop.client = Client(**{"ode.staff_actor":SyntheticStaff(self.shop.actor),"ode.clock":lambda:NOW})
        _, second = j.order(j.customer(Basket(prepare_cart=False)))
        self.assertEqual(checked(j.reply(second["orderId"]),409)["partnerState"],"stock_shortage")
