import unittest

from django.db import IntegrityError, connection, transaction

from . import direct, packing
from .fixture import Basket, NOW, fixture_db
from .lock_fixture import observe_overlap
from .packing_fixture import checked, post, staff
from .partner_fixture import PartnerJourney
from .vendor_fixture import Shop


class DirectTests(unittest.TestCase):
    def setUp(self):
        self.j = PartnerJourney()
        checked(self.j.shop.report(0,1),200)
        _, receipt = self.j.order(self.j.buyer)
        self.order = receipt["orderId"]
        self.path = "/v1/vendor/requests/"+self.order
        self.fields = {"offerId":str(self.j.shop.offer),"quantity":1,"packedAndChecked":True,"expectedVersion":2}

    def ready(self, shop=None, **fields):
        return post((shop or self.j.shop).client,self.path+"/ready",self.fields | fields,"ready")

    def cancel(self):
        return post(self.j.buyer,"/v1/orders/"+self.order+"/cancel",{"expectedVersion":2},"cancel")

    def accept(self):
        return checked(self.j.reply(self.order),200)

    def shortage(self, version=2, shop=None, key="missing"):
        return post((shop or self.j.shop).client,self.path+"/shortage",{"expectedVersion":version},key)

    def test_shortage_review_is_not_resolution(self):
        self.accept()
        checked(self.shortage(1),409)
        checked(self.shortage(shop=Shop()),404)
        hold = checked(self.shortage(),200)
        self.assertEqual(checked(self.shortage(),200),hold)
        checked(self.shortage(3),409)
        checked(self.shortage(key="other"),409)
        checked(self.ready(expectedVersion=3),409)
        customer = checked(self.j.buyer.get("/v1/orders/"+self.order),200)
        self.assertTrue(customer["onHold"] and customer["notice"])
        manager = staff(self.j.site,"manager")[1]
        other = staff(Basket(prepare_cart=False),"manager")[1]
        queue = "/v1/staff/partner-exceptions"
        case, = checked(manager.get(queue),200)["requests"]
        self.assertEqual((case["partnerState"],case["reviewedAt"],case["version"]),("stock_shortage",None,3))
        self.assertEqual(checked(other.get(queue),200)["requests"],[])
        review = "/v1/staff/followup/"+self.order+"/review"
        for client,version,status in ((other,3,404),(self.j.shop.client,3,403),(manager,2,409),
                                      (manager,3,200),(manager,3,200)):
            checked(post(client,review,{"expectedVersion":version},"review"),status)
        case, = checked(manager.get(queue),200)["requests"]
        self.assertTrue(case["reviewedAt"])
        with fixture_db() as db:
            self.assertEqual(db.execute("""SELECT p.state,p.fulfilment_version,v.units,t.expected_paise,t.state,
                (SELECT count(*) FROM followup_review WHERE order_id=p.id),
                (SELECT count(*) FROM cod_collection WHERE order_id=p.id),
                (SELECT count(*) FROM shop_release WHERE order_id=p.id)
                FROM purchase p JOIN partner_request r ON r.order_id=p.id JOIN tender t ON t.order_id=p.id
                JOIN partner_free_stock v ON v.offer_id=r.offer_id WHERE p.id=%s""",(self.order,)).fetchone(),
                ("confirmed",3,0,9500,"due",1,0,0))
        checked(post(self.j.buyer,"/v1/orders/"+self.order+"/cancel",{"expectedVersion":3}),200)
        self.assertEqual(checked(manager.get(queue),200)["requests"],[])

    def test_shortage_loses_to_cancellation(self):
        self.accept()
        cancelled,report = observe_overlap(self,packing,"scoped_order",self.cancel,self.shortage)
        checked(cancelled,200)
        checked(report,409)
        with fixture_db() as db:
            self.assertIsNone(db.execute("SELECT 1 FROM shortage_hold WHERE order_id=%s",(self.order,)).fetchone())

    def test_shortage_blocks_unanswered_acceptance(self):
        checked(self.shortage(1),200)
        checked(self.j.reply(self.order,version=2),409)
        checked(self.cancel(),200)

    def test_shortage_serializes_against_handover(self):
        from . import partner
        self.accept()
        checked(self.ready(),200)
        manager = staff(self.j.site,"manager")[1]
        rider_id,rider = staff(self.j.site,"rider")
        path = "/v1/staff/delivery/orders/"+self.order+"/assign"
        checked(post(manager,path,{"expectedVersion":3,"riderId":str(rider_id)}),200)
        release = {"offerId":self.fields["offerId"],"quantity":1,"expectedVersion":4,
                   "riderId":str(rider_id),"handedOver":True}
        report,handed = observe_overlap(self,partner,"scoped_request",lambda:self.shortage(4),
            lambda:post(self.j.shop.client,self.path+"/collection",release))
        checked(report,200)
        checked(handed,409)
        checked(post(self.j.shop.client,self.path+"/collection",release | {"expectedVersion":5}),409)
        checked(rider.get("/v1/staff/delivery/tasks/"+self.order),404)
        checked(post(self.j.buyer,"/v1/orders/"+self.order+"/cancel",{"expectedVersion":5}),409)
        with fixture_db() as db:
            self.assertEqual(db.execute("""SELECT phase,holder_id,(SELECT count(*) FROM shop_release WHERE order_id=%s)
                FROM delivery_task WHERE order_id=%s""",(self.order,self.order)).fetchone(),("assigned",None,0))

    def test_ready_authority_cutoff_and_replay(self):
        checked(self.ready(expectedVersion=1),409)
        self.accept()
        checked(self.ready(shop=Shop()),404)
        checked(self.ready(expectedVersion=1),409)
        checked(self.ready(packedAndChecked=False),400)
        checked(self.ready(quantity=2),400)
        result = checked(self.ready(),200)
        self.assertEqual(result,checked(self.ready(),200))
        self.assertEqual(checked(self.cancel(),409)["error"],"packing_complete")
        with fixture_db() as db:
            db.execute("UPDATE vendor_grant SET ended_at=now() WHERE id=%s",(self.j.shop.grant,))
        checked(self.ready(),403)

    def test_hold_and_withdrawal_deny_ready(self):
        checked(self.j.reply(self.order,op="decline"),200)
        checked(self.ready(),409)
        _, new = self.j.order(self.j.buyer)
        self.order = new["orderId"]
        self.path = "/v1/vendor/requests/"+self.order
        self.accept()
        with fixture_db() as db:
            db.execute("UPDATE partner_site SET active=false WHERE site_id=%s",(self.j.site.site,))
        checked(self.ready(),409)

    def test_assignment_handover_and_rider_isolation(self):
        self.accept()
        manager = staff(self.j.site,"manager")[1]
        rider_id,rider = staff(self.j.site,"rider")
        second_id,second = staff(self.j.site,"rider")
        orders = "/v1/staff/delivery/orders/"+self.order
        task = "/v1/staff/delivery/tasks/"+self.order
        def assign(target,version):
            return post(manager,orders+"/assign",{"expectedVersion":version,"riderId":str(target)})
        def pickup(client,version,**fields):
            return post(client,task+"/shop-pickup",{"expectedVersion":version,"offerId":self.fields["offerId"],
                            "quantity":1,"received":True}|fields,"pickup")
        def release(shop,target,version,key):
            return post(shop.client,self.path+"/collection",{"expectedVersion":version,"offerId":self.fields["offerId"],
                        "quantity":1,"handedOver":True,"riderId":str(target)},key)
        checked(assign(rider_id,2),404)
        checked(pickup(rider,2),404)
        checked(self.ready(),200)
        checked(assign(rider_id,3),200)
        details = checked(rider.get(task),200)
        self.assertEqual(details["pickupSellerId"],str(self.j.shop.seller))
        self.assertFalse({"address","contact","locality","pickupSite","outstandingPaise"} & details.keys())
        checked(second.get(task),404)
        checked(release(Shop(),rider_id,4,"wrong"),404)
        checked(pickup(rider,4),409)
        checked(post(rider,task+"/pickup",{"expectedVersion":4,"fromRiderId":None,"received":True}),409)
        checked(assign(second_id,4),200)
        checked(rider.get(task),404)
        checked(pickup(rider,5),404)
        checked(release(self.j.shop,rider_id,4,"release"),409)
        checked(pickup(second,5),409)
        collection = checked(self.j.shop.client.get(self.path+"/collection"),200)
        self.assertEqual(collection["riderId"],str(second_id))
        first = checked(release(self.j.shop,second_id,5,"second"),200)
        self.assertEqual(first,checked(release(self.j.shop,second_id,5,"second"),200))
        self.assertEqual(checked(assign(rider_id,6),409)["error"],"shop_receipt_pending")
        checked(pickup(second,6,quantity=2),400)
        ack = checked(pickup(second,6),200)
        self.assertEqual(ack,checked(pickup(second,6),200))
        self.assertEqual(ack["result"],"shop_pickup")
        with fixture_db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM delivery_event WHERE order_id=%s AND reason='shop_pickup'",
                                        (self.order,)).fetchone(),(1,))
            db.execute("UPDATE staff_grant SET ended_at=now() WHERE principal_id=%s",(second_id,))
        checked(pickup(second,6),403)

    def test_assignment_seen_is_not_pickup_and_does_not_follow_reassignment(self):
        self.accept()
        checked(self.ready(), 200)
        manager = staff(self.j.site, "manager")[1]
        rider_id, rider = staff(self.j.site, "rider")
        second_id, second = staff(self.j.site, "rider")  # isolated negative fixture
        queue = "/v1/staff/delivery/tasks"
        task = queue + "/" + self.order
        assign = "/v1/staff/delivery/orders/" + self.order + "/assign"
        def move(target, version):
            checked(post(manager, assign, {"expectedVersion": version, "riderId": str(target)}), 200)
        def seen(client, version=4, assignment=4, key="seen"):
            return post(client, task + "/seen", {"expectedVersion": version, "assignmentVersion": assignment}, key)

        move(rider_id, 3)
        checked(seen(self.j.shop.client), 403)
        checked(seen(manager), 403)
        checked(seen(second), 404)
        checked(seen(rider, version=3), 409)
        checked(seen(rider, assignment=3), 409)
        ack = checked(seen(rider), 200)
        self.assertEqual(checked(seen(rider), 200), ack)
        checked(seen(rider, key="again"), 409)
        checked(seen(rider, version=5), 409)
        self.assertEqual(checked(rider.get(task), 200)["task"], "assigned")
        self.assertFalse(checked(self.j.shop.client.get(self.path + "/collection"), 200)["handedOver"])
        move(second_id, 4)
        self.assertEqual(checked(rider.get(queue), 200)["orders"], [])
        checked(rider.get(task), 404)
        checked(seen(rider), 404)
        self.assertEqual(checked(second.get(queue), 200)["orders"][0]["orderId"], self.order)
        checked(seen(second, 5, 5), 200)
        move(rider_id, 5)
        checked(seen(rider), 409)
        checked(seen(rider, 6, 6), 409)  # earlier key cannot acknowledge a new generation
        checked(seen(rider, 6, 6, "new"), 200)
        with fixture_db() as db:
            self.assertEqual(db.execute("""SELECT count(*),max(p.fulfilment_version),count(t.holder_id)
                FROM assignment_seen a JOIN purchase p ON p.id=a.order_id
                JOIN delivery_task t ON t.order_id=p.id WHERE p.id=%s""", (self.order,)).fetchone(), (3, 6, 0))
            db.execute("UPDATE staff_grant SET ended_at=now() WHERE principal_id=%s", (rider_id,))
        checked(rider.get(queue), 403)
        checked(rider.get(task), 403)
        checked(seen(rider, 6, 6, "new"), 403)

    def test_missing_verified_claim_blocks_packing_not_cancellation(self):
        self.accept()
        with fixture_db() as db:
            db.execute("UPDATE partner_verified_stock SET units=0 WHERE offer_id=%s",(self.j.shop.offer,))
        checked(self.ready(),409)
        checked(self.cancel(),200)

    def test_database_cutoff_and_route_parent(self):
        self.accept()
        with self.assertRaises(IntegrityError), transaction.atomic(), connection.cursor() as cur:
            cur.execute("""INSERT INTO shop_ready(order_id,actor_id,command_key,offer_id,quantity,version,packed_at)
                        VALUES (%s,%s,'orphan-ready',%s,1,3,%s)""",
                        (self.order,self.j.shop.actor,self.j.shop.offer,NOW))
        checked(self.ready(),200)
        with self.assertRaises(IntegrityError), transaction.atomic(), connection.cursor() as cur:
            cur.execute("UPDATE purchase SET state='cancelled' WHERE id=%s",(self.order,))
        rider_id, _ = staff(self.j.site,"rider")
        with self.assertRaises(IntegrityError), transaction.atomic(), connection.cursor() as cur:
            cur.execute("INSERT INTO delivery_task(order_id,rider_id,phase,window_start) VALUES (%s,%s,'assigned',%s)",
                        (self.order,rider_id,NOW))
        with connection.cursor() as cur:
            for table in ("shop_ready","shop_release"):
                cur.execute("SELECT has_table_privilege(current_user,%s,'UPDATE,DELETE')",(table,))
                self.assertFalse(cur.fetchone()[0])

    def test_shop_release_serializes_with_reassignment(self):
        self.accept()
        checked(self.ready(),200)
        manager = staff(self.j.site,"manager")[1]
        rider_id,_ = staff(self.j.site,"rider")
        rival,_ = staff(self.j.site,"rider")
        other_site = Basket(prepare_cart=False)
        other_manager = staff(other_site,"manager")[1]
        other_rider,_ = staff(other_site,"rider")
        path = "/v1/staff/delivery/orders/"+self.order+"/assign"
        def assign(client,target,version):
            return post(client,path,{"riderId":str(target),"expectedVersion":version})
        checked(assign(other_manager,rider_id,3),404)
        checked(assign(manager,other_rider,3),404)
        checked(assign(manager,rider_id,3),200)
        fields = {"offerId":self.fields["offerId"],"quantity":1,"expectedVersion":4,
                  "riderId":str(rider_id),"handedOver":True}
        def release():
            return post(self.j.shop.client,self.path+"/collection",fields,"physical-release")
        ack, stale = observe_overlap(self,direct,"supply",release,lambda:assign(manager,rival,4))
        checked(ack,200)
        checked(stale,409)
        self.assertEqual(checked(assign(manager,rival,5),409)["error"],"shop_receipt_pending")
        with fixture_db() as db:
            db.execute("UPDATE vendor_grant SET ended_at=now() WHERE id=%s",(self.j.shop.grant,))
        checked(release(),403)

    def test_direct_proof_and_cash(self):
        from .direct_fixture import journey
        self.assertEqual(journey(), (9500,9000,500))

    def test_manager_followup_is_scoped_read_only_and_tracks_custody(self):
        queue = "/v1/staff/direct-followup"
        manager_id,manager = staff(self.j.site,"manager")
        other = staff(Basket(prepare_cart=False),"manager")[1]
        rider_id,rider = staff(self.j.site,"rider")
        orders = "/v1/staff/delivery/orders/"+self.order
        tasks = "/v1/staff/delivery/tasks/"+self.order
        unit = {"offerId":self.fields["offerId"], "quantity":1}
        self.accept()
        checked(self.ready(),200)
        checked(post(manager,orders+"/assign",{"expectedVersion":3,"riderId":str(rider_id)}),200)
        self.assertEqual(checked(manager.get(queue),200)["cases"], [])
        checked(post(self.j.shop.client,self.path+"/collection",unit | {"expectedVersion":4,
                     "riderId":str(rider_id),"handedOver":True}),200)
        checked(self.shortage(5),409)
        case, = checked(manager.get(queue),200)["cases"]
        self.assertEqual(set(case),{"orderId","siteId","version","assignedRiderId","recordedHolderId",
                                    "kind","since","reason","elapsedSeconds"})
        self.assertEqual((case["orderId"],case["kind"],case["recordedHolderId"],case["version"]),
                         (self.order,"awaiting_pickup_receipt",None,5))
        self.assertEqual(checked(manager.get(queue,{"after":self.order}),200)["cases"], [])
        checked(post(manager,queue,{}),405)
        self.assertEqual(checked(other.get(queue),200)["cases"],[])
        checked(rider.get(queue),403)
        checked(self.j.shop.client.get(queue),403)
        checked(self.j.buyer.get(queue),401)
        checked(post(rider,tasks+"/shop-pickup",unit | {"expectedVersion":5,"received":True}),200)
        self.assertEqual(checked(manager.get(queue),200)["cases"], [])
        failure = {"expectedVersion":6,"reason":"customer_unavailable"}
        wrong = staff(self.j.site,"rider")[1]
        checked(post(wrong,tasks+"/fail",failure),404)
        checked(post(rider,tasks+"/fail",failure | {"expectedVersion":5}),409)
        for _ in range(2):
            checked(post(rider,tasks+"/fail",failure,"attempt"),200)
        review = "/v1/staff/followup/"+self.order+"/review"
        checked(post(manager,review,{"expectedVersion":7}),200)
        case, = checked(manager.get(queue),200)["cases"]
        self.assertTrue(case["reviewedAt"])
        self.assertEqual((case["kind"],case["reason"],case["recordedHolderId"]),
                         ("failed_delivery","customer_unavailable",str(rider_id)))
        checked(post(manager,orders+"/reattempt",{"expectedVersion":7}),200)
        self.assertEqual(checked(manager.get(queue),200)["cases"], [])
        with fixture_db() as db:
            db.execute("UPDATE staff_grant SET ended_at=now() WHERE principal_id=%s",(manager_id,))
        checked(manager.get(queue),403)

    def test_ready_wins_cancel(self):
        self.accept()
        a,b = observe_overlap(self,direct,"supply",self.ready,self.cancel)
        checked(a,200)
        checked(b,409)
        with fixture_db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM shop_ready WHERE order_id=%s",(self.order,)).fetchone(),(1,))

    def test_cancel_wins_ready(self):
        self.accept()
        a,b = observe_overlap(self,packing,"scoped_order",self.cancel,self.ready)
        checked(a,200)
        checked(b,409)
        with fixture_db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM shop_ready WHERE order_id=%s",(self.order,)).fetchone(),(0,))
