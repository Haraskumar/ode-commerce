"""M2 request and database evidence. No real staff credentials or contact data."""
import unittest
from copy import copy
from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from threading import Event, local
from time import monotonic, sleep
from unittest.mock import patch

from django.db import ProgrammingError, connection, connections, transaction
from django.test import Client, override_settings

from .fixture import Basket, NOW, fixture_db, insert
from . import packing
from .packing_fixture import CHECKLIST, MANAGER, PACKER, PackingOrder, checked, post, staff
from .tests import race
from .test_web import Browser
from .web_config import WEB_SETTINGS


class PackingTests(unittest.TestCase):
    def overlap(self, leading, trailing, *, should_block=True):
        """Pause a real request after its scoped purchase lock; observe the other backend."""
        ready, release, state = Queue(), Event(), local()
        original = packing.scoped_order

        def pause(cur, *args, **kwargs):
            order = original(cur, *args, **kwargs)
            if getattr(state, "lead", False):
                cur.execute("SELECT pg_backend_pid()")
                ready.put(cur.fetchone()[0])
                if not release.wait(15):
                    raise RuntimeError("packing lock test timed out")
            return order

        def run(call, lead):
            state.lead = lead
            try:
                return call()
            finally:
                connections.close_all()

        with patch.object(packing, "scoped_order", pause), ThreadPoolExecutor(max_workers=2) as pool:
            first_request = pool.submit(run, leading, True)
            try:
                blocker = ready.get(timeout=8)
                second_request = pool.submit(run, trailing, False)
                if should_block:
                    with fixture_db() as db:
                        deadline = monotonic()+4
                        # pg_locks is live; pg_stat_activity may cache its backend
                        # list before the trailing fixture connection has opened.
                        while not db.execute("""SELECT EXISTS (SELECT 1 FROM pg_locks l
                            WHERE NOT granted AND %s=ANY(pg_blocking_pids(l.pid)))""",
                                             (blocker,)).fetchone()[0]:
                            if second_request.done():
                                second_request.result()
                                self.fail("trailing transaction finished without waiting")
                            if monotonic() >= deadline:
                                self.fail("expected another backend waiting for the leading transaction")
                            sleep(0.02)
                else:
                    self.assertEqual(second_request.result(timeout=4).status_code, 200)
            finally:
                release.set()
            return first_request.result(timeout=8), second_request.result(timeout=8)

    def test_review_detail_shares_lock_and_rechecks_reassignment(self):
        o = PackingOrder("+12025550181")
        checked(o.assign(), 200)
        read = lambda: o.packer.get(o.task_path)
        a, b = self.overlap(read, read, should_block=False)
        self.assertEqual(a.json(), b.json())
        target, new = staff(o.b, "packer")
        assigned, denied = self.overlap(lambda: o.assign(2,target,"transfer"), read)
        self.assertEqual((assigned.status_code,denied.status_code),(200,404))
        self.assertEqual(new.get(o.task_path).status_code,200)

    def test_review_reassign_against_pick_and_complete(self):
        o = PackingOrder("+12025550182")
        checked(o.assign(),200)
        reservation = checked(o.packer.get(o.task_path),200)["items"][0]["reservationId"]
        new_id, new = staff(o.b,"packer")
        _, denied = self.overlap(lambda:o.assign(2,new_id,"transfer"), lambda:o.pick(o.packer,2,reservation))
        self.assertEqual(denied.status_code,404)
        checked(o.pick(new,3,reservation),200)
        _, denied = self.overlap(lambda:o.assign(4,o.packer_id,"back"),lambda:o.complete(new,4))
        self.assertEqual(denied.status_code,404)
        self.assertEqual(o.counts(),("confirmed",5,3,1,1,0,4))

    def test_review_revoke_during_authorized_work(self):
        o = PackingOrder("+12025550183")
        def end_grant():
            with fixture_db() as db:
                db.execute("UPDATE staff_grant SET ended_at=now() WHERE principal_id=%s",(o.manager_id,))
        assigned, _ = self.overlap(o.assign, end_grant)
        self.assertEqual(assigned.status_code,200)
        self.assertEqual(o.assign().status_code,403)  # cached manager result is not authorization
        r = checked(o.packer.get(o.task_path),200)["items"][0]["reservationId"]
        def disable():
            with fixture_db() as db:
                db.execute("UPDATE principal SET enabled=false WHERE id=%s",(o.packer_id,))
        picked, _ = self.overlap(lambda:o.pick(o.packer,2,r), disable)
        self.assertEqual(picked.status_code,200)
        self.assertEqual(o.pick(o.packer,2,r).status_code,403)
        self.assertEqual(o.complete(o.packer,3).status_code,403)
        self.assertEqual(o.counts(),("confirmed",3,3,1,1,0,2))

    def test_review_cancel_against_assign_or_hold(self):
        o = PackingOrder("+12025550184")
        _, denied = self.overlap(lambda:o.cancel(1),o.assign)
        self.assertEqual(denied.status_code,409)
        self.assertEqual(o.counts(),("cancelled",2,3,0,0,0,1))
        o = PackingOrder("+12025550185")
        checked(o.assign(),200)
        r = checked(o.packer.get(o.task_path),200)["items"][0]["reservationId"]
        def hold():
            return post(o.packer,o.task_path+"/hold",{"expectedVersion":2,"reservationId":r,"reason":"shortage"})
        held, stale = self.overlap(hold,lambda:o.cancel(2))
        self.assertEqual((held.status_code,stale.json()),(200,{"error":"stale_version"}))
        checked(o.cancel(3),200)
        self.assertEqual(o.counts(),("cancelled",4,3,1,0,0,3))

    @override_settings(M1_COD_CAP=1)
    def test_review_cancel_frees_stock_slot_and_cod_allowance(self):
        b = Basket(stock=1)
        _, second = b.new_cart()
        with fixture_db() as db:
            db.execute("UPDATE slot SET capacity=1 WHERE id=%s",(b.slot,))
        order = checked(b.post(),201)["orderId"]
        from .urls import SyntheticActor
        customer = Client(**{"ode.synthetic_actor":SyntheticActor(b.actor),"ode.clock":lambda:NOW})
        def cancel():
            return post(customer,f"/v1/orders/{order}/cancel",{"expectedVersion":1})
        a, next_order = self.overlap(cancel,lambda:b.post(key="next",quote=second))
        self.assertEqual((a.status_code,next_order.status_code),(200,201))
        with fixture_db() as db:
            self.assertEqual(db.execute("SELECT state FROM purchase WHERE slot_id=%s ORDER BY state",
                                        (b.slot,)).fetchall(),[("cancelled",),("received",)])
            self.assertEqual(db.execute("SELECT held FROM lot WHERE id=%s",(b.lot,)).fetchone()[0],1)
            self.assertEqual(db.execute("SELECT booked FROM slot WHERE id=%s",(b.slot,)).fetchone()[0],1)

    def test_packing_scope_and_staff_boundary(self):
        o = PackingOrder("+12025550171")
        elsewhere = Basket(prepare_cart=False)
        _, foreign_manager = staff(elsewhere, "manager", zone_wide=True)
        foreign_packer, _ = staff(elsewhere,"packer")
        same_zone = copy(o.b)
        with fixture_db() as db:
            same_zone.site = insert(db, "site", zone_id=o.b.zone, seller_id=o.b.seller)
        _, other_site = staff(same_zone,"manager")
        other_packer, _ = staff(same_zone,"packer")
        _, whole_zone = staff(same_zone,"manager",zone_wide=True)
        for manager in (foreign_manager,other_site):
            self.assertEqual(manager.get(MANAGER).json()["orders"], [])
            self.assertEqual(manager.get(o.manager_path).status_code,404)
            self.assertEqual(post(manager,o.manager_path+"/assign",{"expectedVersion":1,
                                                                  "packerId":str(o.packer_id)}).status_code,404)
        self.assertEqual(whole_zone.get(o.manager_path).status_code,200)
        self.assertEqual(o.packer.get(MANAGER).status_code,403)
        self.assertEqual(o.manager.get(PACKER).status_code,403)
        self.assertEqual(o.packer.get(o.task_path).status_code,404)
        self.assertEqual(o.customer.get(MANAGER).status_code,401)
        self.assertEqual(o.assign(target=foreign_packer).status_code,404)
        self.assertEqual(o.assign(target=other_packer).json(),{"error":"packer_not_available"})
        self.assertEqual(Client(HTTP_ODE_STAFF_ACTOR=str(o.manager_id)).get(MANAGER).status_code,401)
        for switches in [{"ODE_DISPOSABLE":False},{"M2_ALLOW_SYNTHETIC_STAFF":False},{"ODE_BROWSER_DEMO":True}]:
            with override_settings(**switches):
                self.assertEqual(o.manager.get(MANAGER).status_code,401)
        self.assertEqual(o.counts(),("received",1,3,1,1,0,0))

    @override_settings(M1_COD_CAP=55)
    def test_review_manager_cursor_fields_and_cross_order_key(self):
        o = PackingOrder("+12025550186",stock=51)
        with fixture_db() as db:
            db.execute("UPDATE slot SET capacity=51 WHERE id=%s",(o.b.slot,))
        ids = [o.id]
        for i in range(50):
            _, quote = o.b.new_cart()
            ids.append(checked(o.b.post(key=f"page-{i}",quote=quote),201)["orderId"])
        page = checked(o.manager.get(MANAGER),200)
        tail = checked(o.manager.get(MANAGER,{"after":page["next"]}),200)
        self.assertEqual(len(page["orders"]),50)
        self.assertIsNone(tail["next"])
        self.assertEqual([r["orderId"] for r in page["orders"]+tail["orders"]],sorted(ids))
        self.assertEqual(set(page["orders"][0]),{"orderId","state","version","packing"})
        detail = checked(o.manager.get(o.manager_path),200)
        self.assertEqual(set(detail),{"orderId","state","version","packing","items","siteId","packerId"})
        self.assertEqual(set(detail["items"][0]),{"reservationId","name","pack","quantity","batchRef",
                                                  "expiry","disposition","binRef"})
        checked(o.assign(),200)
        other = post(o.manager,f"{MANAGER}/{ids[1]}/assign",{"expectedVersion":1,"packerId":str(o.packer_id)},
                     "fixture-assign")
        self.assertEqual((other.status_code,other.json()),(409,{"error":"key_conflict"}))
        with fixture_db() as db:
            db.execute("UPDATE principal SET enabled=false WHERE id=%s",(o.manager_id,))
        self.assertEqual(o.assign().status_code,403)

    def test_review_split_lot_success_and_mixed_expiry(self):
        for case,phone in enumerate(("+12025550187","+12025550188","+12025550189")):
            with self.subTest(expired_lots=case):
                o = PackingOrder(phone,qty=2,stock=1,second_lot=True)
                checked(o.assign(),200)
                items = checked(o.packer.get(o.task_path),200)["items"]
                for i,item in enumerate(items):
                    checked(o.pick(o.packer,2+i,item["reservationId"]),200)
                with fixture_db() as db:
                    for item in items[:case]:
                        db.execute("UPDATE lot SET expiry=%s WHERE id=%s",(NOW.date()-timedelta(days=1),item["batchRef"]))
                ack = o.complete(o.packer,4)
                self.assertEqual(ack.status_code,409 if case else 200)
                self.assertEqual(o.complete(o.packer,4).json(),ack.json())
                detail = checked(o.packer.get(o.task_path),200)
                expected = (["awaiting_inspection"]*case + ["picked"]*(2-case)) if case else ["consumed"]*2
                self.assertEqual([item["disposition"] for item in detail["items"]],expected)
                self.assertEqual([item["binRef"] for item in detail["items"]],["BIN-A","BIN-A"])
                with fixture_db() as db:
                    self.assertEqual(db.execute("SELECT cleared,held FROM lot WHERE site_id=%s",(o.b.site,)).fetchall(),
                                     ([(1,1)] if case else [(0,0)])*2)
                    affected = db.execute("SELECT reservation_id FROM packing_expiry_item WHERE order_id=%s AND version=5",
                                          (o.id,)).fetchall()
                    self.assertEqual({str(r[0]) for r in affected},{i["reservationId"] for i in items[:case]})
                    event = db.execute("SELECT reservation_id FROM packing_event WHERE order_id=%s AND version=5",
                                       (o.id,)).fetchone()
                    self.assertEqual(str(event[0]) if event[0] else None,items[0]["reservationId"] if case==1 else None)
                    self.assertEqual(o.counts()[-2:],(0 if case else 2,4))

    def test_packing_reassign_stale_and_replay(self):
        o = PackingOrder("+12025550172")
        first = checked(o.assign(),200)
        self.assertEqual(checked(o.assign(),200),first)
        task = checked(o.packer.get(o.task_path),200)
        self.assertEqual(set(task),{"orderId","state","version","packing","items"})
        self.assertEqual(set(task["items"][0]),{"reservationId","name","pack","quantity","batchRef",
                                               "expiry","disposition","binRef"})
        reservation = task["items"][0]["reservationId"]
        self.assertEqual(o.complete(o.packer,2).json(),{"error":"packing_not_ready"})
        picked = checked(o.pick(o.packer,2,reservation),200)
        self.assertEqual(checked(o.pick(o.packer,2,reservation),200),picked)
        target, new = staff(o.b,"packer")
        self.assertEqual(o.assign(3,target).json(),{"error":"key_conflict"})
        checked(o.assign(3,target,"transfer"),200)
        self.assertEqual(o.packer.get(PACKER).json()["orders"],[])
        self.assertEqual(o.packer.get(o.task_path).status_code,404)
        self.assertEqual(o.pick(o.packer,2,reservation).status_code,404)
        self.assertEqual(o.complete(o.packer,4).status_code,404)
        self.assertEqual(o.complete(new,3).json(),{"error":"stale_version"})
        task = checked(new.get(o.task_path),200)
        self.assertEqual(task["items"][0]["binRef"],"BIN-A")
        bad = post(new,o.task_path+"/complete",{"expectedVersion":4,**CHECKLIST,"labelApplied":False})
        self.assertEqual(bad.json(),{"error":"packing_not_ready"})
        results = race(lambda:o.complete(new,4), lambda:o.complete(new,4))
        self.assertEqual([r.status_code for r in results],[200,200])
        self.assertEqual(results[0].json(),results[1].json())
        self.assertEqual(o.cancel(5).json(),{"error":"packing_complete"})
        self.assertEqual(o.counts(),("packed",5,2,0,1,1,4))
        with fixture_db() as db:
            history = db.execute("""SELECT actor_id,previous_packer,assigned_packer FROM packing_event
                                    WHERE order_id=%s AND reason='reassignment'""",(o.id,)).fetchone()
            self.assertEqual(history,(o.manager_id,o.packer_id,target))
            db.execute("UPDATE staff_grant SET ended_at=now() WHERE principal_id=%s",(target,))
        self.assertEqual(new.get(o.task_path).status_code,403)
        self.assertEqual(o.complete(new,4).status_code,403)
        self.assertEqual(o.customer.get(o.order_path).json()["state"],"packed")

    def test_packing_cancel_unassigned_and_ownership(self):
        o = PackingOrder("+12025550173")
        foreign = Basket(prepare_cart=False)
        from .urls import SyntheticActor
        other = Client(**{"ode.synthetic_actor":SyntheticActor(foreign.actor)})
        self.assertEqual(post(other,o.order_path+"/cancel",{"expectedVersion":1}).status_code,404)
        cancelled = checked(o.cancel(1),200)
        self.assertEqual(checked(o.cancel(1),200),cancelled)
        self.assertEqual(o.counts(),("cancelled",2,3,0,0,0,1))
        self.assertEqual(o.assign(2).status_code,409)
        detail = o.customer.get(o.order_path).json()
        self.assertEqual((detail["payment"],detail["payablePaise"],detail["feePaise"]),("not_due",0,0))
        self.assertEqual(checked(post(o.customer,"/v1/orders",o.checkout,"fixture-checkout"),200),o.received)

    def test_packing_partial_pick_cancel(self):
        o = PackingOrder("+12025550174",qty=2,stock=1,second_lot=True)
        checked(o.assign(),200)
        first, second = checked(o.packer.get(o.task_path),200)["items"]
        checked(o.pick(o.packer,2,first["reservationId"]),200)
        self.assertEqual(o.complete(o.packer,3).json(),{"error":"packing_not_ready"})
        checked(o.cancel(3),200)
        with fixture_db() as db:
            holdings = db.execute("""SELECT r.id,r.disposition,r.bin_ref,b.cleared,b.held FROM reservation r
                                     JOIN lot b ON b.id=r.lot_id WHERE b.site_id=%s""",(o.b.site,)).fetchall()
        by_id = {str(r[0]):r[1:] for r in holdings}
        self.assertEqual(by_id[first["reservationId"]],("awaiting_inspection","BIN-A",1,1))
        self.assertEqual(by_id[second["reservationId"]],("released",None,1,0))
        self.assertEqual(o.packer.get(o.task_path).status_code,404)

    def test_packing_cancel_completion_race(self):
        o = PackingOrder("+12025550175")
        checked(o.assign(),200)
        r = checked(o.packer.get(o.task_path),200)["items"][0]["reservationId"]
        checked(o.pick(o.packer,2,r),200)
        packed, cancelled = race(lambda:o.complete(o.packer,3), lambda:o.cancel(3))
        if packed.status_code == 200:
            self.assertEqual(cancelled.json(),{"error":"packing_complete"})
            self.assertEqual(o.counts(),("packed",4,2,0,1,1,3))
            disposition = "consumed"
        else:
            self.assertEqual((packed.status_code,cancelled.status_code),(404,200))
            self.assertEqual(o.counts(),("cancelled",4,3,1,0,0,3))
            disposition = "awaiting_inspection"
        with fixture_db() as db:
            self.assertEqual(db.execute("SELECT disposition FROM reservation WHERE id=%s",(r,)).fetchone()[0],disposition)

    def test_packing_exception_and_audit_privileges(self):
        o = PackingOrder("+12025550176")
        checked(o.assign(),200)
        item = checked(o.packer.get(o.task_path),200)["items"][0]
        held = post(o.packer,o.task_path+"/hold",{"expectedVersion":2,"reservationId":item["reservationId"],
                                                  "reason":"shortage"})
        self.assertEqual(held.status_code,200,held.content)
        self.assertEqual(o.complete(o.packer,3).status_code,409)
        self.assertIn("notice",o.customer.get(o.order_path).json())
        task = checked(o.packer.get(o.task_path),200)
        self.assertEqual(task["contactRoute"],"manager_connected_call")
        self.assertEqual(o.pick(o.packer,3,item["reservationId"]).status_code,409)
        checked(o.cancel(3),200)
        self.assertEqual(o.counts(),("cancelled",4,3,1,0,0,3))
        for sql in ["UPDATE packing_event SET reason='changed'","DELETE FROM stock_issue",
                    "UPDATE staff_grant SET ended_at=NULL","UPDATE lot SET cleared=0"]:
            with self.assertRaises(ProgrammingError) as denied:
                with transaction.atomic(), connection.cursor() as cur:
                    cur.execute(sql+" WHERE false")
            self.assertEqual(denied.exception.__cause__.sqlstate,"42501")

    def test_packing_browser_cancel_and_csrf(self):
        phone = "+12025550177"
        o = PackingOrder(phone)
        with override_settings(**WEB_SETTINGS, ODE_BROWSER_DEMO=True, ODE_DISPLAY_TEST_CODE=False):
            browser = Browser()
            self.assertEqual(browser.login(phone).status_code,200)
            path = o.order_path + "/cancel"
            key = {"HTTP_IDEMPOTENCY_KEY": "browser-cancel"}
            data = {"expectedVersion": 1}
            self.assertEqual(browser.send("POST",path,data,csrf=False,**key).status_code,403)
            self.assertEqual(o.counts(),("received",1,3,1,1,0,0))
            self.assertEqual(browser.get(o.manager_path).status_code,401)
            self.assertEqual(browser.send("POST",path,data,**key).status_code,200)
            self.assertEqual(browser.send("POST",path,data,**key).status_code,200)
            self.assertEqual(o.counts(),("cancelled",2,3,0,0,0,1))

    def test_packing_expiry_aborts_issue_and_persists_hold(self):
        o = PackingOrder("+12025550178")
        checked(o.assign(),200)
        item = checked(o.packer.get(o.task_path),200)["items"][0]
        checked(o.pick(o.packer,2,item["reservationId"]),200)
        with fixture_db() as db:
            db.execute("UPDATE lot SET expiry=%s WHERE id=%s",(NOW.date()-timedelta(days=1),o.b.lot))
        held = o.complete(o.packer,3)
        self.assertEqual((held.status_code,held.json()["error"]), (409,"packing_hold"))
        self.assertEqual(o.complete(o.packer,3).json(), held.json())
        self.assertIn("notice",o.customer.get(o.order_path).json())
        self.assertEqual(o.counts(),("confirmed",4,3,1,1,0,3))
