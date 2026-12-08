"""Request-boundary checks for browse → cart → quote, using the disposable PostgreSQL database."""
import unittest
from datetime import timedelta
from uuid import uuid4

from django.test import Client

from .fixture import Basket, NOW, fixture_db, insert
from .tests import race
from .urls import SyntheticActor


class ShoppingTests(unittest.TestCase):
    def setUp(self):
        self.b = Basket(stock=4, prepare_cart=False)
        self.client = self.client_for(self.b)
        self.cart = self.create()

    @staticmethod
    def client_for(basket):
        return Client(**{"ode.synthetic_actor": SyntheticActor(basket.actor), "ode.clock": lambda: NOW})

    def create(self):
        r = self.client.post("/v1/carts", {"siteId": str(self.b.site)}, content_type="application/json")
        self.assertEqual(r.status_code, 201, r.content)
        return r.json()

    def items_url(self, cart=None):
        return f"/v1/carts/{(cart or self.cart)['cartId']}/items"

    def add(self, offer=None, quantity=1, cart=None):
        cart = cart or self.cart
        return self.client.post(self.items_url(cart),
                                {"offerId": str(offer or self.b.offer), "quantity": quantity,
                                 "cartVersion": cart["cartVersion"]}, content_type="application/json")

    def quote(self, cart=None, client=None, **extra):
        cart = cart or self.cart
        return (client or self.client).post("/v1/quotes", {"cartId": cart["cartId"],
            "cartVersion": cart["cartVersion"], "delivery": "immediate", "locality": "synthetic-ode", **extra},
            content_type="application/json")

    def order(self, quote, key="submit"):
        return self.client.post("/v1/orders", {"quoteId": quote["quoteId"], "cartVersion": quote["cartVersion"],
            "method": "cod"}, content_type="application/json", HTTP_IDEMPOTENCY_KEY=key)

    def browse(self, path="", **params):
        return Client(**{"ode.clock": lambda: NOW}).get("/v1/catalogue" + path,
                                                       {"siteId": str(self.b.site), **params})

    def write(self, sql, *args):
        with fixture_db() as db:
            db.execute(sql, args)

    def extra_offer(self, price, eligible, **overrides):
        with fixture_db() as db:
            product = insert(db, "product", label="Other pack", category="Snacks")
            sku = insert(db, "sku", product_id=product, pack="100 g", requires_expiry=False)
            seller = overrides.pop("seller", self.b.seller)
            site = overrides.pop("site", self.b.site)
            offer = insert(db, "offer", sku_id=sku, seller_id=seller, unit_paise=price, eligible=eligible,
                           listed=overrides.pop("listed", True))
            insert(db, "lot", site_id=site, offer_id=offer, cleared=overrides.pop("stock", 2), **overrides)
            return offer

    def state(self, count, units):
        with fixture_db() as db:
            for sql, param, expected in [
                ("SELECT count(*) FROM purchase WHERE slot_id=%s", self.b.slot, count),
                ("SELECT booked FROM slot WHERE id=%s", self.b.slot, count),
                ("SELECT sum(held) FROM lot WHERE site_id=%s", self.b.site, units),
                ("""SELECT coalesce(sum(r.qty),0) FROM reservation r JOIN lot b ON b.id=r.lot_id
                    WHERE b.site_id=%s""", self.b.site, units),
                ("""SELECT count(*) FROM charge c JOIN purchase p ON p.id=c.order_id
                    WHERE p.slot_id=%s AND c.kind='fee'""", self.b.slot, count),
                ("""SELECT count(*) FROM tender t JOIN purchase p ON p.id=t.order_id
                    WHERE p.slot_id=%s AND t.state='due'""", self.b.slot, count),
            ]:
                self.assertEqual(db.execute(sql, (param,)).fetchone()[0], expected, sql)
            self.assertIsNone(db.execute("SELECT to_regclass('public.receipt')").fetchone()[0])

    def test_catalogue_scope_search_detail_and_pages(self):
        another = Basket(prepare_cart=False)
        second = self.extra_offer(3000, False)
        hidden = self.extra_offer(3000, False, listed=False)
        sold_out = self.extra_offer(3000, False, held=2)
        self.extra_offer(3000, False, expiry=NOW.date()-timedelta(days=1))
        self.extra_offer(3000, False, seller=another.seller)
        first_page = self.browse(limit=1).json()
        next_page = self.browse(limit=1, after=first_page["next"]).json()
        ids = [p["items"][0]["offerId"] for p in (first_page,next_page)]
        self.assertEqual(ids, sorted(map(str, (second,self.b.offer))))
        self.assertIsNone(next_page["next"])
        self.assertEqual(self.browse("/categories").json()["categories"], ["Essentials","Snacks"])
        self.assertEqual(self.browse(q="sabun",lang="gu").json()["items"][0]["name"], "સાબુ")
        self.assertEqual(self.browse(q="साबुन",lang="hi").json()["items"][0]["name"], "साबुन")
        self.assertEqual(self.browse(category="Snacks").json()["items"][0]["offerId"], str(second))
        detail = self.browse("/"+str(self.b.offer)).json()
        self.assertEqual(set(detail), {"offerId","name","brand","category","variant","pack","imagePath","mrpPaise",
                                      "unitPaise","feeEligible","seller","available","currency","deliveryEstimate"})
        self.assertFalse(self.browse("/"+str(sold_out)).json()["available"])
        for foreign in [hidden,another.offer]:
            self.assertEqual(self.browse("/"+str(foreign)).status_code, 404)
        self.assertEqual(self.browse(limit=51).status_code, 400)
        self.assertEqual(self.browse(private_cost="true").status_code, 400)

    def test_cart_ownership_multiple_carts_and_invalid_input(self):
        other = self.client_for(Basket(prepare_cart=False))
        second = self.create()
        self.assertNotEqual(second["cartId"], self.cart["cartId"])
        listed = self.client.get("/v1/carts").json()["carts"]
        self.assertEqual([c["cartId"] for c in listed], sorted([second["cartId"], self.cart["cartId"]]))
        self.assertEqual(other.get("/v1/carts").json()["carts"], [])
        path = self.items_url()
        for qty in (0,-1,True,1.2,"1",2**31):
            self.assertEqual(self.add(quantity=qty).status_code, 400)
        self.assertEqual(self.add("not-a-uuid").status_code, 400)
        self.assertEqual(self.add(uuid4()).status_code, 404)
        self.assertEqual(self.add(quantity=5).status_code, 409)
        data = {"cartVersion": 1,"offerId": str(self.b.offer),"quantity": 1}
        self.assertEqual(self.client.post(path,{**data,"unitPaise":1},content_type="application/json").status_code,400)
        self.assertEqual(Client().post(path,data,content_type="application/json").status_code,401)
        self.assertEqual(other.get(path[:-6]).status_code,404)
        self.assertEqual(other.post(path,data,content_type="application/json").status_code,404)
        self.cart = self.add().json()
        item_path = path+"/"+str(self.b.offer)
        for verb, body in [(other.put, {"cartVersion":2,"quantity":1}), (other.delete, {"cartVersion":2})]:
            self.assertEqual(verb(item_path, body, content_type="application/json").status_code,404)
        self.assertEqual(self.quote(client=other).status_code,404)
        q = self.quote().json()
        self.assertEqual(other.get("/v1/quotes/"+q["quoteId"]).json(), {"error":"not_found"})
        self.assertEqual(self.client.get("/v1/quotes/"+q["quoteId"]).json(), q)
        self.assertEqual(self.quote(feePaise=1).status_code,400)
        self.state(0,0)

    def test_cart_mutations_invalidate_quote(self):
        self.cart = self.add().json()
        q = self.quote().json()
        path = self.items_url()+"/"+str(self.b.offer)
        self.cart = self.client.put(path,{"cartVersion":2,"quantity":3},content_type="application/json").json()
        self.assertEqual(self.cart["items"][0]["quantity"],3)
        self.assertEqual(self.order(q).json(), {"error":"refresh_quote"})
        stale = self.client.delete(path,{"cartVersion":2},content_type="application/json")
        self.assertEqual(stale.json(), {"error":"refresh_cart"})
        removed = self.client.delete(path,{"cartVersion":3},content_type="application/json").json()
        self.assertEqual((removed["cartVersion"],removed["items"]),(4,[]))
        self.assertEqual(self.quote(removed).status_code,409)
        self.state(0,0)

    def test_changed_terms_and_slot(self):
        self.cart = self.add().json()
        q = self.quote().json()
        self.write("UPDATE offer SET unit_paise=9900 WHERE id=%s",self.b.offer)
        current = self.client.get("/v1/carts/"+self.cart["cartId"]).json()
        self.assertIn("terms_changed",current["items"][0]["warnings"])
        self.assertEqual(self.order(q).json(),{"error":"refresh_quote"})
        q = self.quote().json()
        self.assertEqual(q["payablePaise"],10900)
        self.write("UPDATE offer SET listed=false WHERE id=%s",self.b.offer)
        self.assertEqual(self.order(q).status_code,409)
        self.assertEqual(self.quote().status_code,409)
        self.write("UPDATE offer SET listed=true WHERE id=%s",self.b.offer)
        self.write("UPDATE lot SET cleared=0 WHERE id=%s",self.b.lot)
        self.assertEqual(self.order(q).json(),{"error":"refresh_stock"})
        self.assertEqual(self.quote().json(),{"error":"refresh_stock"})
        self.assertIn("unavailable_quantity", self.client.get("/v1/carts/"+self.cart["cartId"]).json()["items"][0]["warnings"])
        self.write("UPDATE lot SET cleared=4 WHERE id=%s",self.b.lot)
        self.assertEqual(self.quote(locality="elsewhere").status_code,409)
        self.write("UPDATE slot SET closed=true WHERE id=%s",self.b.slot)
        self.assertEqual(self.order(q).json(),{"error":"refresh_slot"})
        self.assertEqual(self.quote().json(),{"error":"refresh_slot"})
        self.state(0,0)

    def test_fee_boundaries_through_quote(self):
        excluded = self.extra_offer(3000,False)
        self.cart = self.add().json()
        self.cart = self.add(excluded).json()
        for price,fee in [(9899,2000),(9900,1000),(19999,1000),(20000,500),(24999,500),(25000,0)]:
            self.write("UPDATE offer SET unit_paise=%s WHERE id=%s",price,self.b.offer)
            q = self.quote().json()
            self.assertEqual((q["eligiblePaise"],q["goodsPaise"],q["feePaise"],q["payablePaise"]),
                             (price,price+3000,fee,price+3000+fee))
        self.state(0,0)

    def test_full_flow_lost_response(self):
        offer = self.browse().json()["items"][0]["offerId"]
        self.cart = self.add(offer).json()
        q = self.quote().json()
        self.state(0,0)
        created = self.order(q)
        self.assertEqual(created.status_code,201,created.content)
        self.assertEqual((created.json()["feePaise"],created.json()["payablePaise"]),(1000,13000))
        replay = self.order(q)
        self.assertEqual((replay.status_code,replay.json()),(200,created.json()))
        self.state(1,1)

    def test_cart_write_races(self):
        path = self.items_url()+"/"+str(self.b.offer)
        self.cart = self.add().json()
        version = self.cart["cartVersion"]
        def change(qty):
            return self.client.put(path,{"cartVersion":version,"quantity":qty},content_type="application/json")
        both = race(lambda: change(2), lambda: change(3))
        self.assertEqual(sorted(r.status_code for r in both),[200,409])
        self.cart = self.client.get("/v1/carts/"+self.cart["cartId"]).json()
        version = self.cart["cartVersion"]
        q = self.quote().json()
        edit, order = race(lambda: change(1), lambda: self.order(q))
        if edit.status_code == 200:
            self.assertEqual((order.status_code,order.json()),(409,{"error":"refresh_quote"}))
            self.state(0,0)
        else:
            self.assertEqual((edit.status_code,edit.json()),(409,{"error":"cart_consumed"}))
            self.assertEqual(order.status_code,201)
            self.state(1,q["items"][0]["quantity"])

    def test_assessment_text_and_cursors(self):
        self.cart = self.add().json()
        for response in [
            self.browse(q="a\x00b"), self.browse("/categories", after="a\x00b"),
            self.browse(category="bad\nname"), self.quote(locality="ode\x00"),
            self.browse(after=""), self.browse("/categories", after=""),
            self.client.get("/v1/carts", {"after": ""}),
        ]:
            self.assertEqual((response.status_code, response.json()), (400, {"error": "invalid_request"}))
        self.state(0, 0)

    def test_assessment_public_scope_and_literal_search(self):
        self.extra_offer(3000, False)
        for query in ["  ", "%", "_"]:
            self.assertEqual(self.browse(q=query).json()["items"], [])
        self.assertEqual(self.browse("/" + str(self.b.offer), lang="hi").json()["name"], "साबुन")
        other = self.browse(q="Other pack", lang="gu").json()["items"]
        self.assertEqual([item["name"] for item in other], ["Other pack"])
        carts = [self.cart, self.create()]
        page = self.client.get("/v1/carts", {"limit": 1}).json()
        more = self.client.get("/v1/carts", {"limit": 1, "after": page["next"]}).json()
        self.assertEqual([page["carts"][0]["cartId"], more["carts"][0]["cartId"]],
                         sorted(cart["cartId"] for cart in carts))
        self.assertIsNone(more["next"])
        self.write("UPDATE zone SET active=false WHERE id=%s", self.b.zone)
        for response in [self.browse(), self.browse("/categories"), self.client.post(
                "/v1/carts", {"siteId": str(self.b.site)}, content_type="application/json")]:
            self.assertEqual(response.status_code, 404)

    def test_assessment_cart_edit_conflicts_and_removal(self):
        self.cart = self.add(quantity=2).json()
        self.cart = self.add(quantity=1).json()
        self.assertEqual(self.cart["items"][0]["quantity"], 3)
        self.assertEqual(self.add(quantity=2).json(), {"error": "unavailable_quantity"})
        missing = self.client.put(self.items_url()+"/"+str(uuid4()),
                                  {"cartVersion": 3, "quantity": 1}, content_type="application/json")
        self.assertEqual(missing.status_code, 404)
        self.write("UPDATE zone SET active=false WHERE id=%s", self.b.zone)
        item = self.items_url()+"/"+str(self.b.offer)
        put = self.client.put(item, {"cartVersion": 3, "quantity": 1}, content_type="application/json")
        for response in (self.add(), put):
            self.assertEqual((response.status_code, response.json()), (409, {"error": "refresh_slot"}))
        self.write("UPDATE offer SET listed=false WHERE id=%s", self.b.offer)
        removed = self.client.delete(item, {"cartVersion": 3}, content_type="application/json")
        self.assertEqual((removed.status_code, removed.json()["items"]), (200, []))
        self.state(0, 0)

    def test_assessment_restrictions_cap_and_expiry(self):
        from django.test import override_settings
        self.cart = self.add().json()
        for flag in ("suspended", "prepaid_only"):
            self.write(f"UPDATE customer SET {flag}=true WHERE id=%s", self.b.customer)
            self.assertEqual(self.quote(cartVersion=1).json(), {"error": "order_restricted"})
            self.write(f"UPDATE customer SET {flag}=false WHERE id=%s", self.b.customer)
        self.write("UPDATE offer SET eligible=false WHERE id=%s", self.b.offer)
        with override_settings(M1_COD_CAP=0):
            q = self.quote().json()
            self.assertEqual((q["eligiblePaise"], q["feePaise"]), (0,2000))
            self.assertEqual(self.order(q).json(), {"error": "active_order_limit"})
        later = Client(**{"ode.synthetic_actor": SyntheticActor(self.b.actor),
                          "ode.clock": lambda: NOW+timedelta(minutes=5)})
        response = later.post("/v1/orders", {"quoteId": q["quoteId"], "cartVersion": 2, "method":"cod"},
                              content_type="application/json", HTTP_IDEMPOTENCY_KEY="expired")
        self.assertEqual(response.json(), {"error": "refresh_quote"})
        self.assertEqual(self.order(q).json()["payablePaise"], 14000)
        self.state(1, 1)

    def test_assessment_locked_window_and_fresh_time(self):
        from unittest.mock import patch
        from . import shopping
        self.cart = self.add().json()
        original = shopping.locked_slot
        shifted = NOW + timedelta(minutes=30)

        def move_before_lock(cur, slot_id, site_id, locality):
            # Commit a real schedule update on a second connection after discovery, before slot lock.
            self.write("UPDATE slot SET starts_at=%s WHERE id=%s", shifted, slot_id)
            return original(cur, slot_id, site_id, locality)

        times = iter([NOW, NOW + timedelta(minutes=1)])
        ticking = Client(**{"ode.synthetic_actor": SyntheticActor(self.b.actor), "ode.clock": lambda: next(times)})
        with patch.object(shopping, "locked_slot", move_before_lock):
            issued = self.quote(client=ticking)
        self.assertEqual(issued.status_code, 201, issued.content)
        self.assertEqual(issued.json()["deliveryEstimate"], shifted.isoformat())
        self.assertEqual(issued.json()["expiresAt"], (NOW+timedelta(minutes=6)).isoformat())
        self.state(0, 0)

    def test_assessment_immediate_fixture_boundaries(self):
        before_open = NOW.replace(hour=5, minute=55)
        self.write("UPDATE slot SET starts_at=%s, ends_at=%s WHERE id=%s",
                   NOW.replace(hour=6), NOW.replace(hour=7), self.b.slot)
        public = Client(**{"ode.clock": lambda: before_open})
        self.assertIsNone(public.get("/v1/catalogue", {"siteId":str(self.b.site)}).json()["deliveryEstimate"])
        client = Client(**{"ode.synthetic_actor": SyntheticActor(self.b.actor), "ode.clock":lambda: before_open})
        self.assertEqual(client.post("/v1/carts", {"siteId":str(self.b.site)}, content_type="application/json").status_code,201)
        self.cart = self.add().json()
        self.assertEqual(self.quote(client=client).json(), {"error":"refresh_slot"})
        self.write("UPDATE slot SET starts_at=%s, ends_at=%s WHERE id=%s", NOW, NOW+timedelta(minutes=10), self.b.slot)
        self.assertEqual(self.quote().json(), {"error":"refresh_slot"})
        self.state(0,0)

    def test_assessment_quote_edit_race(self):
        self.cart = self.add().json()
        def edit():
            return self.client.put(self.items_url()+"/"+str(self.b.offer), {"cartVersion":2,"quantity":2},
                                   content_type="application/json")
        issued, changed = race(self.quote, edit)
        self.assertEqual(changed.status_code,200)
        if issued.status_code == 201:
            self.assertEqual(issued.json()["items"][0]["quantity"],1)
            self.assertEqual(self.order(issued.json()).json(), {"error":"refresh_quote"})
        else:
            self.assertEqual((issued.status_code, issued.json()), (409, {"error":"refresh_cart"}))
        self.state(0,0)

    def test_assessment_cart_site_guards(self):
        import psycopg
        foreign = Basket(prepare_cart=False)
        with self.assertRaises(psycopg.IntegrityError) as denied, fixture_db() as db:
            db.execute("INSERT INTO cart_item(cart_id,offer_id,qty) VALUES (%s,%s,1)",
                       (self.cart["cartId"], foreign.offer))
        self.assertEqual(denied.exception.diag.constraint_name, "cart_item_seller_scope")
        self.cart = self.add().json()
        original = self.quote().json()
        # Slot and site agree on zone, and customer owns cart: only the NEW guard rejects this.
        with self.assertRaises(psycopg.IntegrityError) as denied, fixture_db() as db:
            db.execute("""INSERT INTO quote(customer_id,cart_id,cart_version,policy_id,site_id,
                          zone_id,slot_id,terms,locality,expires_at,eta)
                          SELECT customer_id,cart_id,cart_version,policy_id,%s,%s,%s,
                                 terms,locality,expires_at,eta FROM quote WHERE id=%s""",
                       (foreign.site, foreign.zone, foreign.slot, original["quoteId"]))
        self.assertEqual(denied.exception.diag.constraint_name, "quote_cart_site_scope")
        self.assertEqual(self.client.get("/v1/quotes/"+original["quoteId"]).json(), original)
        self.state(0,0)

    def test_assessment_bigint_boundary_and_storage_error(self):
        from django.db import DataError
        from unittest.mock import patch
        self.cart = self.add(quantity=2).json()
        original = self.quote().json()
        self.write("UPDATE offer SET unit_paise=%s WHERE id=%s", 2**62, self.b.offer)
        for response in [self.quote(), self.order(original)]:
            self.assertEqual((response.status_code, response.json()), (409, {"error": "refresh_cart"}))
        # A storage/adapter error is not proof that a valid client request was bad.
        with patch("m1.shopping.catalogue", side_effect=DataError("private fixture")):
            response = self.browse()
        self.assertEqual((response.status_code, response.json()["error"]), (500, "request_failed"))
        self.assertNotIn(b"private fixture", response.content)
        self.state(0,0)

    def test_assessment_quote_checkout_race(self):
        self.write("UPDATE slot SET capacity=1 WHERE id=%s", self.b.slot)
        self.write("UPDATE lot SET cleared=1 WHERE id=%s", self.b.lot)
        self.cart = self.add().json()
        q = self.quote().json()
        # Separate customer and cart, same last unit/slot, no shared actor lock.
        other = self.client_for(Basket(prepare_cart=False))
        cart = other.post("/v1/carts", {"siteId":str(self.b.site)}, content_type="application/json").json()
        cart = other.post(self.items_url(cart), {"cartVersion":1,"offerId":str(self.b.offer),"quantity":1},
                          content_type="application/json").json()
        issued, placed = race(lambda: self.quote(cart, other), lambda: self.order(q))
        self.assertEqual(placed.status_code,201,placed.content)
        if issued.status_code == 201:
            retry = other.post("/v1/orders", {"cartVersion":2,"quoteId":issued.json()["quoteId"],"method":"cod"},
                               content_type="application/json", HTTP_IDEMPOTENCY_KEY="other")
            self.assertEqual(retry.json(), {"error":"refresh_slot"})
        else:
            self.assertEqual((issued.status_code,issued.json()), (409,{"error":"refresh_slot"}))
        self.state(1,1)
