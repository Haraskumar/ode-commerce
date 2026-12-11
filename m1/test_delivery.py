"""M3 commands through Django, with real ledger rows and independent PostgreSQL sessions."""
import unittest
from copy import copy
from datetime import timedelta
from uuid import uuid4

from django.db import IntegrityError, ProgrammingError, connection, transaction
from django.test import Client, override_settings

from .delivery_fixture import DeliveryOrder
from .packing_fixture import CHECKLIST, PackingOrder, checked, post, staff
from . import delivery
from .lock_fixture import observe_overlap
from .fixture import Basket, NOW, fixture_db, insert
from .tests import race
from .test_web import Browser
from .web_config import WEB_SETTINGS


class DeliveryTests(unittest.TestCase):
    def counts(self, d):
        with fixture_db() as db:
            return db.execute("""
                SELECT p.state,d.phase,d.rider_id,d.holder_id,d.proof_nonce IS NULL,
                (SELECT count(*) FROM cod_collection WHERE order_id=p.id),
                (SELECT coalesce(sum(amount_paise),0) FROM cod_collection WHERE order_id=p.id),
                (SELECT coalesce(sum(actual_paise),0) FROM cash_ack a JOIN cod_collection c
                  ON c.ref=a.collection_ref WHERE c.order_id=p.id),
                (SELECT count(*) FROM delivery_event e WHERE e.order_id=p.id AND reason='delivered')
                FROM purchase p JOIN delivery_task d ON d.order_id=p.id WHERE p.id=%s""",(d.id,)).fetchone()

    def test_delivery_scope_custody_and_reassignment(self):
        d = DeliveryOrder("+12025550191")
        foreign_site = Basket(prepare_cart=False)
        foreign_id, foreign = staff(foreign_site,"rider")
        _, outsider = staff(foreign_site,"manager",zone_wide=True)
        self.assertEqual(d.assign(foreign_id).status_code,404)
        self.assertEqual(outsider.get(d.orders).status_code,404)
        self.assertEqual(d.customer.get(d.tasks).status_code,401)
        self.assertEqual(Client(HTTP_ODE_STAFF_ACTOR=str(d.rider_id)).get(d.tasks).status_code,401)
        for switches in [{"ODE_DISPOSABLE":False},{"M2_ALLOW_SYNTHETIC_STAFF":False},{"ODE_BROWSER_DEMO":True}]:
            with override_settings(**switches):
                self.assertEqual(d.manager.get(d.orders).status_code,401)
        self.assertEqual(d.packed.packer.get(d.tasks).status_code,403)
        self.assertEqual(d.rider.get(d.orders).status_code,403)
        checked(d.assign(),200)
        self.assertEqual(foreign.get(d.tasks).status_code,404)
        pick = checked(d.rider.get(d.tasks),200)
        self.assertEqual(set(pick),{"orderId","state","version","task","pickupSite","fromRiderId"})
        checked(d.pickup(),200)
        last = checked(d.rider.get(d.tasks),200)
        self.assertEqual(set(last),{"orderId","state","version","task","locality","outstandingPaise",
                                    "address","landmark","contact"})
        original_proof = d.proof()
        first, old = d.rider_id,d.rider
        checked(d.cash(amount=3000,key="held"),200)
        old_version = d.version
        d.rider_id,d.rider = staff(d.packed.b,"rider")
        checked(d.assign(),200)
        self.assertEqual(old.get(d.tasks).status_code,404)
        self.assertEqual(old.get("/v1/staff/delivery/tasks").json()["orders"],[])
        self.assertEqual(d.send(old,d.tasks+"/collect",{"amountPaise":3000,"collectionRef":d.collection},
                                key="held",version=old_version-1).status_code,404)
        self.assertEqual(old.get(d.tasks+"/cash").json()["collections"][0]["differencePaise"],3000)
        self.assertEqual(old.get("/v1/staff/delivery/tasks/cash").json()["collections"][0]["orderId"],d.id)
        self.assertEqual(d.rider.get(d.tasks+"/cash").status_code,404)
        self.assertEqual(d.pickup().status_code,409)
        checked(d.pickup(str(first)),200)
        checked(d.send(d.customer,d.codes),200)
        self.assertEqual(d.deliver(original_proof).json()["error"],"wrong_proof")
        self.assertEqual(d.customer.get(d.packed.order_path).json()["outstandingPaise"],10000)
        with fixture_db() as db:
            db.execute("UPDATE staff_grant SET ended_at=now() WHERE principal_id=%s",(d.rider_id,))
        self.assertEqual(d.rider.get(d.tasks).status_code,403)
        self.assertEqual(d.cash(amount=10000).status_code,403)

    def test_delivery_failed_proof_after_actual_cash_and_close(self):
        d = DeliveryOrder("+12025550192")
        checked(d.assign(),200)
        checked(d.pickup(),200)
        proof = d.proof()
        waiting = d.deliver(proof)
        self.assertEqual(waiting.json()["error"],"payment_due")
        self.assertEqual(self.counts(d)[0],"dispatched")
        ref = str(uuid4())
        ver = d.version
        cash_data = {"amountPaise":13000,"collectionRef":ref}
        def collect():
            return post(d.rider,d.tasks+"/collect",{"expectedVersion":ver,**cash_data},"cash")
        both = race(collect,collect)
        self.assertEqual([r.status_code for r in both],[200,200])
        self.assertEqual(both[0].json(),both[1].json())
        d.version = both[0].json()["version"]
        d.collection = ref
        self.assertEqual(d.cash(ref=ref).status_code,409)
        wrong = {**proof,"code":"111111" if proof["code"]!="111111" else "222222"}
        ver = d.version
        first = d.deliver(wrong,key="wrong")
        self.assertEqual((first.status_code,first.json()["result"]),(409,"wrong_proof"))
        self.assertEqual(d.deliver(wrong,key="wrong",version=ver).json(),first.json())
        self.assertEqual(self.counts(d),("dispatched","failed",d.rider_id,d.rider_id,False,1,13000,0,0))
        self.assertIn("notice",d.customer.get(d.packed.order_path).json())
        self.assertEqual(d.deliver(proof).status_code,409)
        checked(d.send(d.manager,d.orders+"/reattempt"),200)
        ver = d.version
        def complete():
            return post(d.rider,d.tasks+"/deliver",{"expectedVersion":ver,"proofId":proof["proofId"],
                        "code":proof["code"]},"deliver")
        a,b = race(complete,complete)
        self.assertEqual((a.status_code,b.status_code),(200,200))
        self.assertEqual(a.json(),b.json())
        d.version = a.json()["version"]
        self.assertEqual(d.deliver(proof).status_code,409)
        self.assertEqual(d.rider.get(d.tasks).status_code,404)
        history = d.rider.get("/v1/staff/delivery/history").json()["orders"]
        self.assertEqual(set(history[0]),{"orderId","state","task","version"})
        self.assertEqual(self.counts(d),("delivered","delivered",d.rider_id,None,True,1,13000,0,1))
        self.assertEqual(d.customer.get(d.codes).status_code,409)
        command = {"expectedVersion":d.version,"actualPaise":12000,"collectionRef":ref,"handoverRef":str(uuid4())}
        self.assertEqual(post(d.rider,d.orders+"/handover",command).status_code,403)
        def receive():
            return post(d.manager,d.orders+"/handover",command,"physical-receipt")
        receipts = race(receive,receive)
        self.assertEqual([r.status_code for r in receipts],[200,200])
        self.assertEqual(receipts[0].json(),receipts[1].json())
        d.version = receipts[0].json()["version"]
        self.assertEqual(d.handover(ref=command["handoverRef"]).json()["error"],"handover_ref_used")
        entry = d.manager.get(d.orders+"/cash").json()["collections"][0]
        self.assertEqual((entry["collectedPaise"],entry["acknowledgedPaise"],entry["differencePaise"]),
                         (13000,12000,1000))
        checked(d.handover(amount=1000),200)
        self.assertEqual(self.counts(d)[5:],(1,13000,13000,1))
        self.assertEqual(d.handover(amount=1).status_code,409)

    @override_settings(DELIVERY_MAX_ATTEMPTS=2,DELIVERY_MAX_ISSUES=2)
    def test_delivery_proof_scope_expiry_budget_and_reissue(self):
        d = DeliveryOrder("+12025550193")
        other = DeliveryOrder("+12025550194")
        for order in (d,other):
            checked(order.assign(),200)
            checked(order.pickup(),200)
        for actor in (d.manager,d.rider,d.packed.packer):
            self.assertEqual(actor.get(d.codes).status_code,401)
            self.assertEqual(post(actor,d.codes,{"expectedVersion":d.version}).status_code,401)
        self.assertEqual(other.customer.get(d.codes).status_code,404)
        # Even the correct code/generation for the other order cannot deliver this parcel.
        self.assertEqual(d.deliver(other.proof()).json()["result"],"wrong_proof")
        checked(d.send(d.manager,d.orders+"/reattempt"),200)
        old = d.proof()
        checked(d.send(d.customer,d.codes),200)
        self.assertEqual(d.send(d.customer,d.codes).status_code,429)
        self.assertEqual(d.deliver(old).json()["result"],"wrong_proof")
        self.assertEqual(d.customer.get(d.codes).status_code,409)
        self.assertEqual(d.send(d.customer,d.codes).status_code,429)  # resend cannot reset failures
        with fixture_db() as db:
            failures,erased = db.execute("SELECT wrong_attempts,proof_nonce IS NULL FROM delivery_task WHERE order_id=%s",
                                         (d.id,)).fetchone()
            self.assertEqual((failures,erased),(2,True))
        for actor in (d.customer,d.manager,d.rider):
            actor.defaults["ode.clock"] = lambda:NOW+timedelta(minutes=16)
        checked(d.send(d.customer,d.codes),200)
        checked(d.send(d.manager,d.orders+"/reattempt"),200)
        fresh = d.proof()
        d.rider.defaults["ode.clock"] = lambda:NOW+timedelta(minutes=21)
        self.assertEqual(d.deliver(fresh).json()["result"],"code_expired")
        self.assertEqual(self.counts(d)[4:],(True,0,0,0,0))

    def test_delivery_concurrent_assign_and_old_command(self):
        d = DeliveryOrder("+12025550195")
        version = d.version
        def assign():
            return post(d.manager,d.orders+"/assign",{"riderId":str(d.rider_id),"expectedVersion":version},"assign")
        a,b = race(assign,assign)
        self.assertEqual((a.status_code,b.status_code),(200,200))
        self.assertEqual(a.json(),b.json())
        d.version=a.json()["version"]
        checked(d.pickup(),200)
        new_id,new = staff(d.packed.b,"rider")
        version = d.version
        old = d.rider
        transfer,collection = race(
            lambda:post(d.manager,d.orders+"/assign",{"expectedVersion":version,"riderId":str(new_id)},"replace"),
            lambda:post(old,d.tasks+"/collect",{"expectedVersion":version,"amountPaise":13000,
                       "collectionRef":str(uuid4())},"race-cash"))
        if transfer.status_code==200:
            self.assertEqual(collection.status_code,404)
            self.assertEqual(self.counts(d)[5],0)
        else:
            self.assertEqual(transfer.json()["error"],"stale_version")
            self.assertEqual(collection.status_code,200)
            d.version=collection.json()["version"]
            checked(d.assign(new_id,key="fresh"),200)
            self.assertEqual(self.counts(d)[5],1)
        self.assertEqual(old.get(d.tasks).status_code,404)
        self.assertEqual(new.get(d.tasks).json()["fromRiderId"],str(d.rider_id))

    def test_delivery_wrong_transitions_and_audit_privileges(self):
        p = PackingOrder("+12025550196")
        rider_id,rider = staff(p.b,"rider")
        self.assertEqual(post(p.manager,f"/v1/staff/delivery/orders/{p.id}/assign",
                              {"expectedVersion":1,"riderId":str(rider_id)}).status_code,404)
        for table in ("cod_collection","cash_ack","delivery_event"):
            with self.assertRaises(ProgrammingError) as denied:
                with transaction.atomic(), connection.cursor() as cur:
                    cur.execute(f"DELETE FROM {table} WHERE false")
            self.assertEqual(denied.exception.__cause__.sqlstate,"42501")

    def test_delivery_customer_cookie_csrf_and_reissue(self):
        phone = "+12025550198"
        d = DeliveryOrder(phone)
        # The suite deliberately shares one disposable database. Start the HTTPS
        # scenario in its own send-budget window, not after dozens of peers
        # have already used the same loopback address at exactly fixture noon.
        browser_time = NOW + timedelta(hours=2)
        d.manager.defaults["ode.clock"] = lambda: browser_time
        checked(d.assign(),200)
        with override_settings(**WEB_SETTINGS, ODE_BROWSER_DEMO=True, ODE_DISPLAY_TEST_CODE=False):
            customer = Browser()
            customer.now = browser_time
            checked(customer.login(phone),200)
            initial = checked(customer.get(d.codes),200)
            payload = {"expectedVersion":d.version}
            key = {"HTTP_IDEMPOTENCY_KEY":"browser-reissue"}
            self.assertEqual(customer.send("POST",d.codes,payload,csrf=False,**key).status_code,403)
            ack = checked(customer.send("POST",d.codes,payload,**key),200)
            self.assertNotIn("code",ack)
            self.assertEqual(customer.send("POST",d.codes,payload,**key).json(),ack)
            self.assertNotEqual(initial["proofId"],customer.get(d.codes).json()["proofId"])
            checked(customer.send("POST","/v1/auth/logout",{}),200)
            self.assertEqual(customer.get(d.codes).status_code,401)

    def test_delivery_cannot_finish_without_evidence_or_self_acknowledge(self):
        d = DeliveryOrder("+12025550197")
        checked(d.assign(),200)
        checked(d.pickup(),200)
        with self.assertRaises(IntegrityError) as denied:
            with transaction.atomic(), connection.cursor() as cur:
                cur.execute("""UPDATE delivery_task SET phase='delivered',holder_id=NULL,delivered_at=%s,
                               proof_nonce=NULL WHERE order_id=%s""",(NOW,d.id))
        self.assertEqual(denied.exception.__cause__.sqlstate,"23514")
        self.assertEqual(self.counts(d)[0],"dispatched")
        with self.assertRaises(IntegrityError) as denied:
            with transaction.atomic(), connection.cursor() as cur:
                cur.execute("UPDATE purchase SET state='delivered' WHERE id=%s",(d.id,))
        self.assertEqual(denied.exception.__cause__.sqlstate,"23514")
        checked(d.cash(amount=3000),200)
        first_ref = d.collection
        with fixture_db() as db:
            db.execute("""INSERT INTO staff_grant(principal_id,role,zone_id,site_id)
                          VALUES (%s,'manager',%s,%s)""",(d.rider_id,d.packed.b.zone,d.packed.b.site))
        attempted = d.send(d.rider,d.orders+"/handover",{"actualPaise":3000,"collectionRef":first_ref,
                                                        "handoverRef":str(uuid4())})
        self.assertEqual(attempted.json(),{"error":"independent_receiver_required"})
        checked(d.cash(amount=10000),200)
        checked(d.handover(amount=10100),200)
        rows = checked(d.manager.get(d.orders+"/cash"),200)["collections"]
        by_ref = {r["collectionRef"]:r for r in rows}
        self.assertEqual((by_ref[first_ref]["heldPaise"],by_ref[d.collection]["heldPaise"],
                          by_ref[d.collection]["overagePaise"]),(3000,0,100))
        self.assertEqual(self.counts(d)[5:],(2,13000,10100,0))

    def overlap(self, leading, trailing):
        return observe_overlap(self, delivery, "scoped", leading, trailing)

    def test_review_assignment_rotates_without_refilling_budget(self):
        d = DeliveryOrder("+12025550101")
        checked(d.assign(),200)
        for _ in range(2):
            checked(d.send(d.customer,d.codes),200)
        old = d.proof()
        self.assertEqual(d.send(d.customer,d.codes).status_code,429)
        checked(d.pickup(),200)
        former = d.rider_id
        d.rider_id,d.rider = staff(d.packed.b,"rider")
        checked(d.assign(d.rider_id),200)
        rotated = d.proof()
        self.assertNotEqual(old["proofId"],rotated["proofId"])
        self.assertEqual(old["expiresAt"],rotated["expiresAt"])
        self.assertEqual(d.send(d.customer,d.codes).status_code,429)
        checked(d.pickup(str(former)),200)
        self.assertEqual(d.deliver(old).json()["error"],"wrong_proof")
        checked(d.send(d.manager,d.orders+"/reattempt"),200)
        checked(d.cash(),200)
        checked(d.deliver(rotated),200)
        with fixture_db() as db:
            self.assertEqual(db.execute("SELECT wrong_attempts,issues FROM delivery_task WHERE order_id=%s",
                                        (d.id,)).fetchone(),(1,3))

    def test_review_failed_custody_cash_and_code_lifecycle(self):
        d = DeliveryOrder("+12025550102")
        checked(d.assign(),200)
        checked(d.pickup(),200)
        version = d.version
        zero = d.cash(amount=0)
        self.assertEqual((zero.status_code,zero.json()),(400,{"error":"invalid_request"}))
        self.assertEqual(d.rider.get(d.tasks).json()["version"],version)
        proof = d.proof()
        for reason in ("customer_unavailable","customer_refused","payment_unavailable"):
            checked(d.send(d.rider,d.tasks+"/fail",{"reason":reason}),200)
            failed = checked(d.rider.get(d.tasks),200)
            self.assertEqual(set(failed),{"orderId","state","task","version","outstandingPaise"})
            self.assertEqual(failed["outstandingPaise"],13000)
            checked(d.send(d.manager,d.orders+"/reattempt"),200)
        for client in (d.customer,d.manager,d.rider):
            client.defaults["ode.clock"] = lambda: NOW+timedelta(minutes=16)
        self.assertEqual(d.customer.get(d.codes).json(),{"error":"code_expired"})
        self.assertEqual(d.deliver(proof).json()["error"],"code_unavailable")
        with fixture_db() as db:
            self.assertEqual(db.execute("SELECT proof_nonce IS NULL,issues,wrong_attempts FROM delivery_task WHERE order_id=%s",
                                        (d.id,)).fetchone(),(True,0,0))
        checked(d.cash(amount=1500),200)
        self.assertEqual(checked(d.rider.get(d.tasks),200)["outstandingPaise"],11500)
        self.assertEqual(self.counts(d)[0:2],("dispatched","failed"))

    def test_review_reassign_blocks_detail_and_old_proof(self):
        d = DeliveryOrder("+12025550103")
        checked(d.assign(),200)
        checked(d.pickup(),200)
        proof = d.proof()
        old_id,old = d.rider_id,d.rider
        new_id,new = staff(d.packed.b,"rider")
        moved, denied = self.overlap(lambda:d.assign(new_id),lambda:old.get(d.tasks))
        self.assertEqual((moved.status_code,denied.status_code),(200,404))
        d.rider = new
        checked(d.pickup(str(old_id)),200)
        v = d.version
        moved, denied = self.overlap(lambda:d.assign(old_id),lambda:d.deliver(proof,version=v))
        self.assertEqual((moved.status_code,denied.status_code),(200,404))
        self.assertEqual(self.counts(d)[2:4],(old_id,new_id))

    def test_review_issue_and_staff_revocation_overlap(self):
        d = DeliveryOrder("+12025550104")
        checked(d.assign(),200)
        checked(d.pickup(),200)
        proof = d.proof()
        v = d.version
        new, stale = self.overlap(lambda:d.send(d.customer,d.codes), lambda:d.deliver(proof,version=v))
        self.assertEqual((new.status_code,stale.json()),(200,{"error":"stale_version"}))
        def revoke_manager():
            with fixture_db() as db:
                db.execute("UPDATE staff_grant SET ended_at=now() WHERE principal_id=%s",(d.packed.manager_id,))
        view,_ = self.overlap(lambda:d.manager.get(d.orders), revoke_manager)
        self.assertEqual(view.status_code,200)
        self.assertEqual(d.manager.get(d.orders).status_code,403)
        def disable_rider():
            with fixture_db() as db:
                db.execute("UPDATE principal SET enabled=false WHERE id=%s",(d.rider_id,))
        v=d.version
        paid,_ = self.overlap(lambda:d.cash(key="before-disable"),disable_rider)
        self.assertEqual(paid.status_code,200)
        self.assertEqual(d.cash(ref=d.collection,key="before-disable",version=v).status_code,403)
        self.assertEqual(self.counts(d)[5:],(1,13000,0,0))

    def test_review_distinct_collection_and_handover_contention(self):
        d = DeliveryOrder("+12025550105")
        checked(d.assign(),200)
        checked(d.pickup(),200)
        v = d.version
        ref_a,ref_b = str(uuid4()),str(uuid4())
        def collect(ref,key,version):
            return post(d.rider,d.tasks+"/collect",{"amountPaise":8000,"collectionRef":ref,
                        "expectedVersion":version},key)
        a,b = self.overlap(lambda:collect(ref_a,"collect-a",v),lambda:collect(ref_b,"collect-b",v))
        self.assertEqual((a.status_code,b.json()),(200,{"error":"stale_version"}))
        d.version = a.json()["version"]
        self.assertEqual(collect(ref_b,"collect-b",d.version).json(),{"error":"collection_exceeds_due"})
        d.collection=ref_a
        checked(d.handover(3000),200)
        _,second = staff(d.packed.b,"manager")
        v=d.version
        def acknowledge(client,key):
            return post(client,d.orders+"/handover",{"actualPaise":5000,"collectionRef":ref_a,
                        "handoverRef":str(uuid4()),"expectedVersion":v},key)
        a,b = self.overlap(lambda:acknowledge(d.manager,"ack-a"),lambda:acknowledge(second,"ack-b"))
        self.assertEqual((a.status_code,b.json()),(200,{"error":"stale_version"}))
        v=a.json()["version"]
        self.assertEqual(acknowledge(second,"ack-b").json(),{"error":"handover_closed"})
        self.assertEqual(self.counts(d)[5:],(1,8000,8000,0))
        with fixture_db() as db:
            events = dict(db.execute("SELECT operation,count(*) FROM delivery_event WHERE order_id=%s GROUP BY operation",
                                     (d.id,)).fetchall())
        self.assertEqual((events["collect"],events["handover"]),(1,2))

    @override_settings(M1_COD_CAP=1)
    def test_review_sql_guards_and_delivery_releases_cap(self):
        d = DeliveryOrder("+12025550106")
        outsider = Basket(prepare_cart=False)
        wrong_id, _ = staff(outsider,"manager")
        with fixture_db() as db:
            owner = db.execute("SELECT customer_id FROM purchase WHERE id=%s",(d.id,)).fetchone()[0]
        _, q = d.packed.b.new_cart(owner)
        def again():
            return post(d.customer,"/v1/orders",{"quoteId":str(q),"cartVersion":2,"method":"cod"},"next-sale")
        self.assertEqual(again().json(),{"error":"active_order_limit"})

        def rejected(sql, params, guard):
            with self.assertRaises(IntegrityError) as result:
                with transaction.atomic(), connection.cursor() as cur:
                    cur.execute(sql, params)
            self.assertEqual(result.exception.__cause__.sqlstate,"23514")
            self.assertIn(guard,result.exception.__cause__.diag.context)
        for table,column in (("cod_collection","amount_paise"),("cash_ack","actual_paise"),
                             ("delivery_event","reason"),("delivery_stop","address")):
            with self.assertRaises(ProgrammingError) as denied:
                with transaction.atomic(), connection.cursor() as cur:
                    cur.execute(f"UPDATE {table} SET {column}={column} WHERE false")
            self.assertEqual(denied.exception.__cause__.sqlstate,"42501")
        with self.assertRaises(ProgrammingError) as denied:
            with transaction.atomic(), connection.cursor() as cur:
                cur.execute("SELECT address FROM delivery_stop WHERE false")
        self.assertEqual(denied.exception.__cause__.sqlstate,"42501")
        rejected("INSERT INTO delivery_task(order_id,rider_id,phase) VALUES (%s,%s,'delivered')",
                 (d.id,d.rider_id),"preserve_completed_task")
        checked(d.assign(),200)
        collect = "INSERT INTO cod_collection VALUES (%s,%s,%s,%s,%s)"
        rejected(collect,(uuid4(),d.id,d.rider_id,100,NOW),"check_cod_collection")
        checked(d.pickup(),200)
        rejected(collect,(uuid4(),d.id,wrong_id,100,NOW),"check_cod_collection")
        rejected(collect,(uuid4(),d.id,d.rider_id,13001,NOW),"check_cod_collection")
        checked(d.cash(),200)
        checked(d.deliver(d.proof()),200)
        self.assertEqual(again().status_code,201)
        rejected("UPDATE delivery_task SET delivered_at=delivered_at WHERE order_id=%s",(d.id,),"preserve_completed_task")
        rejected("UPDATE purchase SET state='dispatched' WHERE id=%s",(d.id,),"preserve_completed_task")
        ack = "INSERT INTO cash_ack VALUES (%s,%s,%s,%s,%s)"
        with fixture_db() as db:
            insert(db,"staff_grant",principal_id=d.rider_id,role="manager",zone_id=d.packed.b.zone,site_id=d.packed.b.site)
        rejected(ack,(uuid4(),d.collection,d.rider_id,100,NOW),"check_cod_ack")
        rejected(ack,(uuid4(),d.collection,wrong_id,100,NOW),"check_cod_ack")
        revoked,_ = staff(d.packed.b,"manager")
        with fixture_db() as db:
            db.execute("UPDATE staff_grant SET ended_at=now() WHERE principal_id=%s",(revoked,))
        rejected(ack,(uuid4(),d.collection,revoked,100,NOW),"check_cod_ack")
        checked(d.handover(amount=13000),200)
        rejected(ack,(uuid4(),d.collection,d.packed.manager_id,1,NOW),"check_cod_ack")
        self.assertEqual(self.counts(d)[5:],(1,13000,13000,1))

    @override_settings(M1_COD_CAP=55)
    def test_review_scopes_and_pagination(self):
        d = DeliveryOrder("+12025550107")
        b = d.packed.b
        other_site = copy(b)
        with fixture_db() as db:
            other_site.site = insert(db,"site",zone_id=b.zone,seller_id=b.seller)
            db.execute("UPDATE lot SET cleared=50 WHERE id=%s",(b.lot,))
            db.execute("UPDATE slot SET capacity=51 WHERE id=%s",(b.slot,))
            owner = db.execute("SELECT customer_id FROM purchase WHERE id=%s",(d.id,)).fetchone()[0]
        wrong_id, wrong = staff(other_site,"manager")
        _, zone_manager = staff(other_site,"manager",zone_wide=True)
        self.assertEqual(wrong.get(d.orders).status_code,404)
        self.assertEqual(post(wrong,d.orders+"/assign",{"riderId":str(d.rider_id),"expectedVersion":4}).status_code,404)
        self.assertEqual(zone_manager.get(d.orders).status_code,200)
        orders = [d]
        for _ in range(50):
            _,q = b.new_cart(owner)
            made = checked(post(d.customer,"/v1/orders",{"quoteId":str(q),"cartVersion":2,"method":"cod"}),201)
            child = copy(d)
            child.id = made["orderId"]
            manage = f"/v1/staff/packing/orders/{child.id}"
            task = f"/v1/staff/packing/tasks/{child.id}"
            checked(post(d.packed.manager,manage+"/assign",{"packerId":str(d.packed.packer_id),"expectedVersion":1}),200)
            item = checked(d.packed.packer.get(task),200)["items"][0]
            checked(post(d.packed.packer,task+"/pick",{"expectedVersion":2,"reservationId":item["reservationId"],
                                                     "binRef":"PAGE"}),200)
            checked(post(d.packed.packer,task+"/complete",{"expectedVersion":3,**CHECKLIST}),200)
            child.orders = "/v1/staff/delivery/orders/"+child.id
            child.tasks = "/v1/staff/delivery/tasks/"+child.id
            child.codes = "/v1/orders/"+child.id+"/delivery-code"
            orders.append(child)
        def pages(client,path,field,ident,expected):
            self.assertEqual(client.get(path,{"after":""}).status_code,400)
            page = checked(client.get(path),200)
            self.assertEqual(len(page[field]),50)
            tail = checked(client.get(path,{"after":page["next"]}),200)
            self.assertIsNone(tail["next"])
            self.assertEqual([row[ident] for row in page[field]+tail[field]],sorted(expected))
        ids = [o.id for o in orders]
        pages(zone_manager,"/v1/staff/delivery/orders","orders","orderId",ids)
        for o in orders:
            checked(o.assign(),200)
        pages(d.rider,"/v1/staff/delivery/tasks","orders","orderId",ids)
        for o in orders:
            checked(o.pickup(),200)
            checked(o.cash(),200)
            checked(o.deliver(o.proof()),200)
        pages(d.rider,"/v1/staff/delivery/history","orders","orderId",ids)
        refs = [o.collection for o in orders]
        for client,path in [(zone_manager,"/v1/staff/delivery/orders/cash"),(d.rider,"/v1/staff/delivery/tasks/cash")]:
            pages(client,path,"collections","collectionRef",refs)
        handover = {"collectionRef":d.collection,"handoverRef":str(uuid4()),"actualPaise":12000,
                    "expectedVersion":d.version}
        self.assertEqual(wrong.get("/v1/staff/delivery/orders/cash").json()["collections"],[])
        self.assertEqual(post(wrong,d.orders+"/handover",handover).status_code,404)
        with self.assertRaises(IntegrityError) as denied:
            with transaction.atomic(), connection.cursor() as cur:
                cur.execute("INSERT INTO cash_ack VALUES (%s,%s,%s,%s,%s)",
                            (uuid4(),d.collection,wrong_id,12000,NOW))
        self.assertEqual(denied.exception.__cause__.sqlstate,"23514")
        checked(post(zone_manager,d.orders+"/handover",handover),200)
