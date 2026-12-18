import os
import unittest
from unittest.mock import patch
from uuid import uuid4

from django.db import ProgrammingError, connection, transaction

from . import addresses
from .fixture import Basket, fixture_db, insert
from .packing_fixture import checked, post, staff
from .partner_fixture import PartnerJourney


class AddressTests(unittest.TestCase):
    def test_missing_key_and_no_implicit_legacy_decryption(self):
        j = PartnerJourney()
        addr = uuid4()
        path = "/v1/addresses/"+str(addr)
        fields = {"address":"Fixture","locality":"synthetic-ode","siteId":str(j.site.site),
                  "landmark":"","contact":"Ring","expectedVersion":0,"saved":True}
        unavailable = {"error":"destination_protection_unavailable"}
        with patch.dict(os.environ,ODE_ADDRESS_SYNTHETIC_KEYS="{}"):
            self.assertEqual(checked(j.buyer.put(path,fields,content_type="application/json"),503),unavailable)
        self.assertEqual(checked(j.buyer.get("/v1/addresses"),200)["addresses"],[])
        checked(j.buyer.put(path,fields,content_type="application/json"),200)
        with patch.dict(os.environ,ODE_ADDRESS_SYNTHETIC_KEYS="{}"):
            self.assertEqual(checked(j.buyer.get("/v1/addresses"),503),unavailable)
        # Use the DPAPI header even on hosts without Windows. The upgrade drill uses real legacy bytes.
        with fixture_db() as db:
            db.execute("UPDATE customer_destination SET sealed=%s WHERE id=%s",
                       (bytes.fromhex("01000000d08c9ddf0115d1118c7a00c04fc297eb"),addr))
        with patch.object(addresses,"protect") as legacy:
            self.assertEqual(checked(j.buyer.get("/v1/addresses"),503),unavailable)
            legacy.assert_not_called()

    def test_only_context_bearing_stop_projections_are_granted(self):
        for name in ("m5_owner_stop","m5_rider_destination"):
            with self.assertRaises(ProgrammingError) as denial, transaction.atomic(), connection.cursor() as cur:
                cur.execute(f"SELECT * FROM {name}(%s,%s)",(uuid4(),uuid4()))
            self.assertEqual(denial.exception.__cause__.sqlstate,"42501")

    def test_single_shop_quantities_preview_and_quote(self):
        j = PartnerJourney()
        with fixture_db() as db:
            db.execute("UPDATE partner_verified_stock SET units=3 WHERE offer_id=%s",(j.shop.offer,))
            product = insert(db,"product",label="Fictional second product")
            sku = insert(db,"sku",product_id=product,pack="1 pack",requires_expiry=False)
            extra = insert(db,"offer",sku_id=sku,seller_id=j.shop.seller,unit_paise=4000,eligible=False)
        checked(j.shop.report(0,3),200)
        checked(j.shop.report(0,1,"second",offer=extra),200)
        cart = checked(j.add(j.buyer,j.cart(j.buyer),qty=2),200)
        cart = checked(j.add(j.buyer,cart,offer=extra),200)
        self.assertEqual(cart["estimate"],{"goodsPaise":19000,"feePaise":1000,"payablePaise":20000,
                                         "requiresConsolidation":False})
        self.assertEqual(sorted(l["quantity"] for l in cart["items"]),[1,2])
        checked(j.add(j.buyer,cart,qty=2),409)
        checked(j.add(j.buyer,cart,offer=j.site.offer),409)
        self.assertEqual(checked(j.quote(j.buyer,cart),201)["payablePaise"],20000)
        with fixture_db() as db:
            self.assertEqual(db.execute("SELECT booked FROM slot WHERE id=%s",(j.site.slot,)).fetchone(),(0,))
            self.assertEqual(db.execute("SELECT count(*) FROM partner_request WHERE site_id=%s",(j.site.site,)).fetchone(),(0,))


    def test_owned_versioned_destination_and_frozen_receipt(self):
        j = PartnerJourney()
        foreign = j.customer(Basket(prepare_cart=False))
        addr = str(uuid4())
        path = "/v1/addresses/"+addr
        fields = {"address":"Fictional house A","locality":"synthetic-ode","siteId":str(j.site.site),
                  "landmark":"Fixture well","contact":"Knock twice","expectedVersion":0,"saved":True}
        def put(client, **changes):
            return client.put(path,fields | changes,content_type="application/json")
        checked(put(j.buyer,locality="not served"),409)
        checked(put(j.buyer,contact=""),400)
        a = checked(put(j.buyer),200)
        self.assertEqual(checked(put(j.buyer),200),a)
        self.assertEqual(checked(foreign.get("/v1/addresses"),200)["addresses"],[])
        checked(put(foreign,expectedVersion=1),404)
        checked(j.shop.report(0,1),200)
        cart = checked(j.add(j.buyer,j.cart(j.buyer)),200)
        body = {"cartId":cart["cartId"],"cartVersion":2,"delivery":"immediate","locality":fields["locality"],
                "addressId":addr,"addressVersion":1}
        fcart = checked(j.add(foreign,j.cart(foreign)),200)
        checked(post(foreign,"/v1/address-quotes",body | {"cartId":fcart["cartId"]}),409)
        q = checked(post(j.buyer,"/v1/address-quotes",body),201)
        checked(put(j.buyer,address="Fictional house B",expectedVersion=1),200)
        checked(post(j.buyer,"/v1/address-quotes",body),409)
        receipt = checked(j.submit(j.buyer,q,"address-order"),201)
        self.assertEqual(receipt,checked(j.submit(j.buyer,q,"address-order"),200))
        self.assertNotIn(fields["address"],str(receipt))
        with fixture_db() as db:
            from .addresses import unpack
            frozen = db.execute("SELECT a.sealed FROM quote_destination a JOIN purchase p ON p.quote_id=a.quote_id WHERE p.id=%s",
                                (receipt["orderId"],)).fetchone()[0]
            self.assertNotIn(fields["address"].encode(),bytes(frozen))
            self.assertEqual(unpack({"sealed":frozen,"address_id":addr,"version":1,"site_id":j.site.site,
                                     "locality":fields["locality"],"customer_id":j.site.customer})["address"],fields["address"])
        order = receipt["orderId"]
        own_path = "/v1/orders/"+order+"/destination"
        checked(j.buyer.delete(path,{"expectedVersion":2},content_type="application/json"),200)
        self.assertEqual(checked(j.buyer.get("/v1/addresses"),200)["addresses"],[])
        self.assertEqual(checked(j.buyer.get(own_path),200)["address"],fields["address"])
        checked(foreign.get(own_path),404)
        checked(j.shop.client.get(own_path),401)
        checked(j.reply(order),200)
        manager = staff(j.site,"manager")[1]
        rid,rider = staff(j.site,"rider")
        rid2,second = staff(j.site,"rider")
        unit = {"offerId":str(j.shop.offer),"quantity":1}
        tasks = "/v1/staff/delivery/tasks/"+order
        assign = "/v1/staff/delivery/orders/"+order+"/assign"
        shop = "/v1/vendor/requests/"+order
        checked(post(j.shop.client,shop+"/ready",unit | {"expectedVersion":2,"packedAndChecked":True}),200)
        checked(post(manager,assign,{"expectedVersion":3,"riderId":str(rid)}),200)
        self.assertNotIn("address",checked(rider.get(tasks),200))
        checked(post(j.shop.client,shop+"/collection",unit | {"expectedVersion":4,"riderId":str(rid),"handedOver":True}),200)
        checked(post(rider,tasks+"/shop-pickup",unit | {"expectedVersion":5,"received":True}),200)
        with patch.dict(os.environ,ODE_ADDRESS_SYNTHETIC_KEYS="{}"):
            for response in (rider.get(tasks), j.buyer.get(own_path)):
                self.assertEqual(checked(response,503),{"error":"destination_protection_unavailable"})
            checked(foreign.get(own_path),404)
        self.assertEqual(checked(rider.get(tasks),200)["address"],fields["address"])
        checked(post(manager,assign,{"expectedVersion":6,"riderId":str(rid2)}),200)
        checked(rider.get(tasks),404)
        self.assertNotIn("contact",checked(second.get(tasks),200))
        checked(post(second,tasks+"/pickup",{"expectedVersion":7,"received":True,"fromRiderId":str(rid)}),200)
        self.assertEqual(checked(second.get(tasks),200)["contact"],fields["contact"])
        for relation in ("quote_destination","customer_destination"):
            with self.assertRaises(ProgrammingError), transaction.atomic(), connection.cursor() as cur:
                cur.execute(f"SELECT sealed FROM {relation}")
