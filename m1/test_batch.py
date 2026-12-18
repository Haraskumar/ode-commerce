import base64
import json
import secrets
import unittest
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from django.db import IntegrityError, ProgrammingError, connection, transaction
from django.test import Client
from psycopg.types.json import Jsonb

from . import address_crypto, checkout, partner, shopping
from .checkout import Denied
from .delivery_fixture import DeliveryOrder
from .fixture import Basket, NOW, fixture_db, insert
from .identity import LOGIN, mailbox
from .lock_fixture import observe_overlap
from .packing_fixture import checked, post, staff
from .partner_fixture import PartnerJourney
from .urls import LocalSessionChannel
from .vendor_fixture import Shop


class BatchTests(unittest.TestCase):
    def test_cart_withdrawal_races(self):
        for deactivate in (False,True):
            j = PartnerJourney()
            checked(j.shop.report(0,1),200)
            cart = j.cart(j.buyer)
            if deactivate:
                cart = checked(j.add(j.buyer,cart),200)
            def edit():
                if not deactivate:
                    return j.add(j.buyer,cart)
                return j.buyer.put(f"/v1/carts/{cart['cartId']}/items/{j.shop.offer}",
                                   {"quantity":1,"cartVersion":cart["cartVersion"]},content_type="application/json")
            def withdraw():
                if not deactivate:
                    return j.shop.report(1,0,"withdraw")
                with fixture_db() as db:
                    db.execute("UPDATE partner_site SET active=false WHERE site_id=%s",(j.site.site,))
                return SimpleNamespace(status_code=200)
            rejected,_ = observe_overlap(self,shopping,"partner_item",edit,withdraw,should_block=False)
            self.assertEqual(checked(rejected,409),{"error":"refresh_cart"})
            actual = checked(j.buyer.get("/v1/carts/"+cart["cartId"]),200)
            self.assertEqual(actual["cartVersion"],cart["cartVersion"])
            self.assertEqual([i["quantity"] for i in actual["items"]],[1] if deactivate else [])

    def test_delete_scope_and_quote_race(self):
        j = PartnerJourney()
        addr = str(uuid4())
        path = "/v1/addresses/"+addr
        fields = {"address":"Fixture A","contact":"Ring","landmark":"","locality":"synthetic-ode","siteId":str(j.site.site),
                  "saved":True,"expectedVersion":0}
        def write(**changes):
            return j.buyer.put(path,fields|changes,content_type="application/json")
        checked(write(),200)
        foreign = j.customer(Basket(prepare_cart=False))
        def delete(client,version):
            return client.delete(path,{"expectedVersion":version},content_type="application/json")
        checked(delete(foreign,1),404)
        checked(delete(j.buyer,2),409)
        checked(delete(Client(),1),401)
        checked(j.shop.report(0,1),200)
        cart = checked(j.add(j.buyer,j.cart(j.buyer)),200)
        payload = {"cartId":cart["cartId"],"cartVersion":2,"delivery":"immediate","locality":fields["locality"],
                   "addressId":addr,"addressVersion":1}
        q,_ = observe_overlap(self,shopping,"locked_slot",lambda:post(j.buyer,"/v1/address-quotes",payload),
                              lambda:write(expectedVersion=1,address="Fixture B"))
        receipt = checked(j.submit(j.buyer,checked(q,201),"buy"),201)
        stop = "/v1/orders/"+receipt["orderId"]+"/destination"
        self.assertEqual(checked(j.buyer.get(stop),200)["address"],"Fixture A")
        checked(foreign.get(stop),404)
        with fixture_db() as db:
            db.execute("UPDATE principal SET enabled=false WHERE id=%s",(j.site.actor,))
        checked(delete(j.buyer,2),401)
        checked(j.buyer.get(stop),401)

    def test_crypto_rotation_tamper_and_aad(self):
        keys = {k:base64.b64encode(secrets.token_bytes(32)).decode() for k in ("old","new")}
        env = {"ODE_ADDRESS_PROFILE":"staging","ODE_ADDRESS_STAGING_ACTIVE":"old",
               "ODE_ADDRESS_STAGING_KEYS":json.dumps(keys)}
        row = {"customer_id":uuid4(),"address_id":uuid4(),"version":1,"site_id":uuid4(),"locality":"fixture"}
        fields = {"contact":"fixture"}
        blob = address_crypto.seal(fields,row,env)
        rotated = env|{"ODE_ADDRESS_STAGING_ACTIVE":"new"}
        self.assertEqual(address_crypto.open_fields(blob,row,rotated),fields)
        self.assertNotEqual(blob,address_crypto.seal(fields,row,rotated))
        for ciphertext,ctx,conf in ((blob[:-1]+bytes([blob[-1]^1]),row,env),(blob,row|{"version":2},env),
                                    (blob,row|{"address_id":uuid4()},env),(blob,row,{}),
                                    (blob,row,env|{"ODE_ADDRESS_STAGING_KEYS":json.dumps({"old":keys["new"]})}),
                                    (blob,row,env|{"ODE_M1_SYNTHETIC":"disposable"})):
            with self.assertRaises(Denied):
                address_crypto.open_fields(ciphertext,ctx,conf)

    def multiline_shop(self):
        j = PartnerJourney()
        with fixture_db() as db:
            db.execute("UPDATE partner_verified_stock SET units=3 WHERE offer_id=%s",(j.shop.offer,))
            product = insert(db,"product",label="Second")
            sku = insert(db,"sku",product_id=product,pack="1",requires_expiry=False)
            extra = insert(db,"offer",sku_id=sku,seller_id=j.shop.seller,unit_paise=4900,eligible=True)
            db.execute("INSERT INTO partner_verified_stock VALUES (%s,1)",(extra,))
        checked(j.shop.report(0,3),200)
        checked(j.shop.report(0,1,"s",offer=extra),200)
        return j, extra

    def test_multiline_claim_and_cancellation(self):
        j, extra = self.multiline_shop()
        def buy(buyer,lines):
            cart = j.cart(buyer)
            for offer,qty in lines:
                cart = checked(j.add(buyer,cart,offer=offer,qty=qty),200)
            q = checked(j.quote(buyer,cart),201)
            return checked(j.submit(buyer,q,str(uuid4())),201)
        # The overlap is only on the second requested item. The loser must not consume its free unit.
        a = buy(j.buyer,[(j.shop.offer,2),(extra,1)])
        b = buy(j.customer(Basket(prepare_cart=False)),[(extra,1),(j.shop.offer,1)])
        self.assertEqual((a["feePaise"],a["payablePaise"]),(1000,20900))
        win,lose = observe_overlap(self,partner,"lock_supply",lambda:j.reply(a["orderId"]),lambda:j.reply(b["orderId"]))
        checked(win,200)
        self.assertTrue(checked(lose,409)["onHold"])
        with fixture_db() as db:
            self.assertEqual(dict(db.execute("SELECT offer_id,units FROM partner_free_stock WHERE offer_id=ANY(%s)",
                                           ([j.shop.offer,extra],)).fetchall()),{j.shop.offer:1,extra:0})
        cancel = "/v1/orders/"+a["orderId"]+"/cancel"
        for _ in range(2):
            checked(post(j.buyer,cancel,{"expectedVersion":2},"cancel"),200)
        with fixture_db() as db:
            self.assertEqual(dict(db.execute("SELECT offer_id,units FROM partner_free_stock WHERE offer_id=ANY(%s)",
                                            ([j.shop.offer,extra],)).fetchall()),{j.shop.offer:3,extra:1})
            self.assertEqual(db.execute("""SELECT t.state,s.booked FROM purchase p JOIN tender t ON t.order_id=p.id
                JOIN slot s ON s.id=p.slot_id WHERE p.id=%s""",(a["orderId"],)).fetchone(),("cancelled",1))

    def multiline_quote(self, j, extra):
        cart = checked(j.add(j.buyer,j.cart(j.buyer),qty=2),200)
        cart = checked(j.add(j.buyer,cart,offer=extra),200)
        return checked(j.quote(j.buyer,cart),201)

    def test_multiline_unavailable_checkout_and_incomplete_claim(self):
        j, extra = self.multiline_shop()
        quote = self.multiline_quote(j, extra)
        checked(j.shop.report(1,0,"withdraw",offer=extra),200)
        self.assertEqual(checked(j.submit(j.buyer,quote,"buy"),409),{"error":"refresh_stock"})
        with fixture_db() as db:
            self.assertEqual(db.execute("""SELECT c.consumed,s.booked,p.id FROM quote q JOIN cart c ON c.id=q.cart_id
                JOIN slot s ON s.id=q.slot_id LEFT JOIN purchase p ON p.quote_id=q.id WHERE q.id=%s""",
                (quote["quoteId"],)).fetchone(),(False,0,None))
        checked(j.shop.report(2,1,"restore",offer=extra),200)
        order = checked(j.submit(j.buyer,quote,"buy"),201)["orderId"]
        # Short only the non-representative line. 0013's one-offer guard alone would allow this.
        with fixture_db() as db:
            other = db.execute("""SELECT g.offer_id FROM direct_goods g JOIN partner_request r USING(order_id)
                WHERE g.order_id=%s AND g.offer_id<>r.offer_id""",(order,)).fetchone()[0]
            db.execute("UPDATE partner_verified_stock SET units=0 WHERE offer_id=%s",(other,))
        self.reject_sql("guard_complete_claim", """INSERT INTO partner_decision
            (order_id,actor_id,command_key,digest,happened_at,outcome,ready_at,delivery_eta,version)
            VALUES (%s,%s,'forced','fixture',%s,'accepted',%s,%s,2)""",(order,j.shop.actor,NOW,NOW,NOW))
        self.assertEqual(checked(j.reply(order),409)["partnerState"],"stock_shortage")
        with fixture_db() as db:
            self.assertEqual(db.execute("""SELECT count(*),bool_and(f.units=v.units) FROM direct_goods g
                JOIN partner_free_stock f USING(offer_id) JOIN partner_verified_stock v USING(offer_id)
                WHERE g.order_id=%s""",(order,)).fetchone(),(2,True))

    def test_multiline_bill_rejects_equal_total_with_wrong_quantity(self):
        j, extra = self.multiline_shop()
        quote = self.multiline_quote(j, extra)
        original = checkout.write_order
        def misbill(cur, q, terms, items, holds):
            changed = [i | {"qty":1,"price":2*i["price"]} if i["qty"]==2 else i for i in items]
            return original(cur,q,terms,changed,holds)
        payload = {"quoteId":quote["quoteId"],"cartVersion":quote["cartVersion"],"method":"cod"}
        with patch.object(checkout,"write_order",misbill), self.assertRaises(IntegrityError) as failure:
            checkout.submit(j.site.actor,"buy",payload,lambda:NOW)
        self.assertIn("check_initial_bill",failure.exception.__cause__.diag.context)
        self.assertEqual(checked(j.submit(j.buyer,quote,"buy"),201)["payablePaise"],20900)

    def reject_sql(self, guard, sql, params):
        with self.assertRaises(IntegrityError) as failure, transaction.atomic(), connection.cursor() as cur:
            cur.execute(sql,params)
        cause = failure.exception.__cause__
        self.assertEqual(cause.sqlstate,"23514")
        self.assertIn(guard,cause.diag.context)

    def test_dispatch_runtime_privileges_and_godown_manifest(self):
        with connection.cursor() as cur:
            for column in ("shop_order_id","godown_order_id","pickup_manifest"):
                cur.execute("""SELECT has_column_privilege(current_user,'delivery_task',%s,'UPDATE')""",(column,))
                self.assertEqual(cur.fetchone(),(column=="pickup_manifest",))
            for table in ("shop_ready","shop_release"):
                cur.execute("SELECT has_column_privilege(current_user,%s,'manifest','UPDATE')",(table,))
                self.assertFalse(cur.fetchone()[0])
        with self.assertRaises(ProgrammingError) as denial, transaction.atomic(), connection.cursor() as cur:
            cur.execute("UPDATE delivery_task SET shop_order_id=NULL WHERE false")
        self.assertEqual(denial.exception.__cause__.sqlstate,"42501")
        d = DeliveryOrder("+12025550179")
        self.reject_sql("check_empty_pickup_manifest","""INSERT INTO delivery_task(order_id,rider_id,phase,pickup_manifest)
            VALUES (%s,%s,'assigned','[]')""",(d.id,d.rider_id))
        checked(d.assign(),200)
        self.reject_sql("preserve_pickup_manifest","UPDATE delivery_task SET pickup_manifest='[]' WHERE order_id=%s",(d.id,))
        checked(d.pickup(),200)
        with connection.cursor() as cur:
            cur.execute("SELECT godown_order_id::text,shop_order_id,pickup_manifest FROM delivery_task WHERE order_id=%s",(d.id,))
            self.assertEqual(cur.fetchone(),(d.id,None,None))

    def accepted_order(self, j, extra):
        order = checked(j.submit(j.buyer,self.multiline_quote(j,extra),"buy"),201)["orderId"]
        checked(j.reply(order),200)
        items = [{"offerId":str(j.shop.offer),"quantity":2},{"offerId":str(extra),"quantity":1}]
        return order, sorted(items,key=lambda item:item["offerId"])

    def test_multiline_manifest_sql_guards(self):
        j, extra = self.multiline_shop()
        order, items = self.accepted_order(j,extra)
        shop = "/v1/vendor/requests/"+order
        rid,rider = staff(j.site,"rider")
        manager = staff(j.site,"manager")[1]
        with connection.cursor() as cur:
            cur.execute("SELECT offer_id FROM partner_request WHERE order_id=%s",(order,))
            representative, = cur.fetchone()
        partial = Jsonb(items[:1])
        self.reject_sql("check_attested_manifest","""INSERT INTO shop_ready
            (order_id,actor_id,command_key,offer_id,quantity,version,packed_at,manifest)
            VALUES (%s,%s,'bad',%s,%s,3,%s,%s)""",(order,j.shop.actor,representative,items[0]["quantity"],NOW,partial))
        checked(post(j.shop.client,shop+"/ready",{"expectedVersion":2,"items":items,"packedAndChecked":True}),200)
        self.reject_sql("check_empty_pickup_manifest","""INSERT INTO delivery_task
            (order_id,shop_order_id,rider_id,phase,pickup_manifest) VALUES (%s,%s,%s,'assigned',%s)""",
            (order,order,rid,Jsonb(items)))
        checked(post(manager,"/v1/staff/delivery/orders/"+order+"/assign",{"expectedVersion":3,"riderId":str(rid)}),200)
        pickup = "UPDATE delivery_task SET holder_id=rider_id,phase='in_transit',pickup_manifest=%s WHERE order_id=%s"
        self.reject_sql("check_direct_pickup",pickup,(Jsonb(items),order))
        self.reject_sql("preserve_pickup_manifest","UPDATE delivery_task SET pickup_manifest=%s WHERE order_id=%s",
                        (Jsonb(items),order))
        self.reject_sql("check_attested_manifest","""INSERT INTO shop_release
            (order_id,assignment_version,rider_id,actor_id,command_key,offer_id,version,handed_at,manifest)
            VALUES (%s,4,%s,%s,'bad',%s,5,%s,%s)""",(order,rid,j.shop.actor,representative,NOW,partial))
        checked(post(j.shop.client,shop+"/collection",{"expectedVersion":4,"riderId":str(rid),
                                                      "items":items,"handedOver":True}),200)
        other = staff(j.site,"rider")[0]
        self.reject_sql("guard_pending_shop_receipt","UPDATE delivery_task SET rider_id=%s WHERE order_id=%s",(other,order))
        self.reject_sql("check_pickup_manifest",pickup,(partial,order))
        checked(post(rider,"/v1/staff/delivery/tasks/"+order+"/shop-pickup",
                     {"expectedVersion":5,"items":items,"received":True}),200)
        self.reject_sql("preserve_pickup_manifest","UPDATE delivery_task SET pickup_manifest=NULL WHERE order_id=%s",(order,))

    def test_multiline_handover_reassignment_delivery_and_cod(self):
        j, extra = self.multiline_shop()
        j.buyer = Client(REMOTE_ADDR="127.0.0.24", **{"ode.local_session":LocalSessionChannel(),"ode.clock":lambda:NOW})
        phone = "+12025550180"
        challenge = checked(post(j.buyer,"/v1/auth/customer/challenges",{"phone":phone,"purpose":LOGIN}),202)
        checked(post(j.buyer,"/v1/auth/customer/verify",
                     {**challenge,"code":mailbox.take(phone,challenge["challengeId"])}),200)
        order, items = self.accepted_order(j,extra)
        shop = "/v1/vendor/requests/"+order
        task = "/v1/staff/delivery/tasks/"+order
        orders = "/v1/staff/delivery/orders/"+order
        customer = "/v1/orders/"+order
        manager = staff(j.site,"manager")[1]
        rid,rider = staff(j.site,"rider")
        second_id,second = staff(j.site,"rider")

        def attest(client, path, version, **fields):
            def submit(lines):
                return post(client,path,{"expectedVersion":version,"items":lines,**fields},"physical")
            for invalid, status in ((items[:1],409),(items+[items[0]],400),
                                    ([items[0] | {"quantity":3},items[1]],409),
                                    (items+[{"offerId":str(j.site.offer),"quantity":1}],409)):
                with self.subTest(path=path,status=status):
                    checked(submit(invalid),status)
            result = checked(submit(items),200)
            self.assertEqual(result,checked(submit(items[::-1]),200))
            return result

        self.assertEqual(attest(j.shop.client,shop+"/ready",2,packedAndChecked=True)["state"],"packed")
        self.assertEqual(checked(post(j.buyer,customer+"/cancel",{"expectedVersion":3}),409)["error"],"packing_complete")
        checked(post(manager,orders+"/assign",{"expectedVersion":3,"riderId":str(rid)}),200)
        self.assertEqual(checked(j.shop.client.get(shop+"/collection"),200)["items"],items)
        self.assertEqual(partner.manifest(checked(rider.get(task),200)["items"]),items)
        attest(j.shop.client,shop+"/collection",4,handedOver=True,riderId=str(rid))
        attest(rider,task+"/shop-pickup",5,received=True)
        checked(post(manager,orders+"/assign",{"expectedVersion":6,"riderId":str(second_id)}),200)
        checked(rider.get(task),404)
        checked(post(rider,task+"/shop-pickup",{"expectedVersion":5,"items":items,"received":True},"physical"),404)
        self.assertEqual(checked(second.get(task),200)["fromRiderId"],str(rid))
        checked(post(second,task+"/pickup",{"expectedVersion":7,"received":True,"fromRiderId":str(rid)}),200)
        proof = checked(j.buyer.get(customer+"/delivery-code"),200)
        evidence = {"proofId":proof["proofId"],"code":proof["code"]}
        self.assertEqual(checked(post(second,task+"/deliver",dict(evidence,expectedVersion=8)),409)["error"],"payment_due")
        ref = str(uuid4())
        for client,path,data in (
            (second,task+"/collect",{"expectedVersion":9,"amountPaise":20900,"collectionRef":ref}),
            (second,task+"/deliver",dict(evidence,expectedVersion=10)),
            (manager,orders+"/handover",{"expectedVersion":11,"actualPaise":20900,
                                         "collectionRef":ref,"handoverRef":str(uuid4())})):
            result = checked(post(client,path,data,"retry"),200)
            self.assertEqual(checked(post(client,path,data,"retry"),200),result)
        checked(second.get(task),404)
        with fixture_db() as db:
            self.assertEqual(db.execute("""SELECT p.state,t.state,d.pickup_manifest,k.manifest,h.manifest,
                c.rider_id,c.amount_paise,a.actual_paise FROM purchase p JOIN tender t ON t.order_id=p.id
                JOIN delivery_task d ON d.order_id=p.id JOIN shop_ready k ON k.order_id=p.id
                JOIN shop_release h ON h.order_id=p.id JOIN cod_collection c ON c.order_id=p.id
                JOIN cash_ack a ON a.collection_ref=c.ref WHERE p.id=%s""",(order,)).fetchall(),
                [("delivered","collected",items,items,items,second_id,20900,20900)])

    def test_cross_shop_cart_writers(self):
        j = PartnerJourney()
        second = Shop(sku=j.shop.sku)
        with fixture_db() as db:
            db.execute("INSERT INTO partner_site VALUES (%s,%s,true,12,4)",(j.site.site,second.seller))
        for shop in (j.shop,second):
            checked(shop.report(0,1),200)
        cart = j.cart(j.buyer)
        a,b = observe_overlap(self,shopping,"partner_item",lambda:j.add(j.buyer,cart),
                              lambda:j.add(j.buyer,cart,offer=second.offer))
        fresh = checked(a,200)
        checked(b,409)
        self.assertEqual(checked(j.add(j.buyer,fresh,offer=second.offer),409),{"error":"unsupported_partner_basket"})
        # Force a miss in the advisory precheck so the real database trigger decides.
        def miss_precheck(execute, sql, params, many, context):
            if "JOIN offer incoming" in sql:
                sql = sql.replace("LIMIT 1","LIMIT 0")
            return execute(sql,params,many,context)
        with connection.execute_wrapper(miss_precheck):
            self.assertEqual(checked(j.add(j.buyer,fresh,offer=second.offer),409),{"error":"refresh_cart"})
        def unrelated_check(execute, sql, params, many, context):
            if "INSERT INTO cart_item" in sql:
                params = (*params[:2],0,*params[3:])
            return execute(sql,params,many,context)
        with connection.execute_wrapper(unrelated_check):
            self.assertEqual(checked(j.buyer.put(f"/v1/carts/{fresh['cartId']}/items/{j.shop.offer}",
                {"quantity":1,"cartVersion":fresh["cartVersion"]},content_type="application/json"),500)["error"],
                "request_failed")
        with connection.cursor() as cur:
            cur.execute("SELECT count(*) FROM cart_item WHERE cart_id=%s",(cart["cartId"],))
            self.assertEqual(cur.fetchone(),(1,))
