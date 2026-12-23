"""Application interruption only, on a newly created synthetic shift."""
import json
import secrets
import subprocess
import unittest
from uuid import uuid4

from . import test_rehearsal as fixture
from .stack import ProxyShift


class CrashTests(unittest.TestCase):
    def facts(self):
        flow = self.flow
        with flow.db("ode_operator") as db:
            row = db.execute("""SELECT p.fulfilment_version,t.phase,t.holder_id::text,
                (SELECT count(*) FROM shop_release), (SELECT count(*) FROM delivery_event WHERE reason='shop_pickup'),
                (SELECT count(*) FROM cod_collection),(SELECT coalesce(sum(amount_paise),0) FROM cod_collection),
                (SELECT count(*) FROM cash_ack),(SELECT coalesce(sum(actual_paise),0) FROM cash_ack),
                (SELECT count(*) FROM purchase),(SELECT sum(booked) FROM slot),
                (SELECT count(*) FROM command_result),(SELECT count(*) FROM partner_request)
                FROM purchase p JOIN delivery_task t ON t.order_id=p.id""").fetchall()
            stock = {str(k):v for k,v in db.execute("SELECT offer_id,units FROM partner_free_stock")}
            self.assertEqual([stock[k] for k in flow.offers],[8,9])
            self.assertEqual(len(row),1)
            self.assertEqual(row[0][9:],(1,1,1,1))
            return row[0][:9]

    def interrupt(self, portal, path, expected, **fields):
        before = self.facts()
        body = {"expectedVersion":before[0],**fields}
        key = str(uuid4())
        for stage, exit_code in (("before",71),("after",72)):
            child = self.flow.shift.worker("ode_operator",self.flow.shift.folder,module="m1.crash_worker")
            with child:
                try:
                    child.communicate(json.dumps(dict(cookies=portal.cookies,stage=stage,path=path,
                                                      key=key,body=body)),timeout=25)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
                    raise
                self.assertEqual(child.returncode,exit_code)
            self.assertEqual(self.facts(),before if stage=="before" else expected)
        # Fresh request, same authorized actor, exact key, generation, amount and reference.
        result = portal.request(path,body,key=key)
        self.assertEqual(result["version"],expected[0])
        self.assertEqual(self.facts(),expected)
        print("DRILL",path.split("/")[-1],"before=rollback after=durable retry=200",
              "version",expected[0],"release/pickup/collections/paise/receipts/paise",expected[3:])
        return body,key

    def test_commit_boundaries(self):
        flow = self.flow = fixture.Rehearsal()
        shift = flow.shift = ProxyShift(uuid4(),secrets.token_hex(32))
        shift.create(uuid4())
        with shift.running():
            shift.owner()
            flow.provision()
            flow.buyer = fixture.Portal(shift)
            with shift.listeners() as (workers,cert):
                flow.buyer.trust(cert)
                flow.buyer.request("/v1/auth/customer/verify",flow.challenge(flow.buyer,workers))
                flow.begin(cert)
        with shift.running(), shift.listeners() as (_,cert):
            for portal in flow.people+[flow.buyer]:
                portal.trust(cert)
            flow.intake(True,1)
            receipt = flow.buyer.request("/v1/orders",flow.payload,key=flow.key)
            self.assertEqual((receipt["payablePaise"],receipt["feePaise"]),(12000,1000))
            order = receipt["orderId"]
            shop = "/v1/vendor/requests/"+order+"/"
            manager = "/v1/staff/delivery/orders/"+order+"/"
            task = "/v1/staff/delivery/tasks/"+order+"/"
            flow.shop.request(shop+"accept",{"expectedVersion":1,"prepMinutes":7})
            flow.shop.request(shop+"ready",{"expectedVersion":2,"packedAndChecked":True,"items":flow.items})
            actor = flow.rider.actor
            flow.manager.request(manager+"assign",{"expectedVersion":3,"riderId":actor})
            self.assertEqual(self.facts(),(4,"assigned",None,0,0,0,0,0,0))
            self.interrupt(flow.shop,shop+"collection",(5,"assigned",None,1,0,0,0,0,0),
                           handedOver=True,riderId=actor,items=flow.items)
            self.interrupt(flow.rider,task+"shop-pickup",(6,"in_transit",actor,1,1,0,0,0,0),
                           items=flow.items,received=True)
            proof = flow.buyer.request("/v1/orders/"+order+"/delivery-code")
            ref = str(uuid4())
            body,key = self.interrupt(flow.rider,task+"collect",(7,"in_transit",actor,1,1,1,12000,0,0),
                                      amountPaise=12000,collectionRef=ref)
            flow.rider.request(task+"deliver",{"expectedVersion":7,"proofId":proof["proofId"],"code":proof["code"]})
            flow.rider.request(task+"collect",body,404,key=key)
            self.interrupt(flow.manager,manager+"handover",(9,"delivered",None,1,1,1,12000,1,12000),
                           actualPaise=12000,collectionRef=ref,handoverRef=str(uuid4()))
            flow.close()
            with flow.db("ode_operator") as db:
                self.assertEqual(db.execute("SELECT operation FROM delivery_event ORDER BY version").fetchall(),
                                 [(op,) for op in ("assign","shop-pickup","collect","deliver","handover")])
                self.assertEqual(db.execute("SELECT qty,unit_paise FROM charge ORDER BY unit_paise").fetchall(),
                                 [(1,1000),(1,3000),(2,4000)])
        print("PASS 8 abrupt exits: lost checkout response, paused restart, stock 8/9, 1 booking, "
              "one custody chain, 12000/12000, closed rider replay denied")


if __name__ == "__main__":
    unittest.main(verbosity=2)
