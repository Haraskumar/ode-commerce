"""Synthetic own-stock order and staff capabilities, never exposed by HTTP."""
from uuid import uuid4

from .packing_fixture import PackingOrder, checked, fixture_db, post, staff


class DeliveryOrder:
    def __init__(self, phone):
        self.packed = PackingOrder(phone)
        p = self.packed
        checked(p.assign(),200)
        item = checked(p.packer.get(p.task_path),200)["items"][0]
        checked(p.pick(p.packer,2,item["reservationId"]),200)
        self.version = checked(p.complete(p.packer,3),200)["version"]
        self.id = p.id
        self.manager = p.manager
        self.customer = p.customer
        self.rider_id,self.rider = staff(p.b,"rider")
        self.orders = f"/v1/staff/delivery/orders/{self.id}"
        self.tasks = f"/v1/staff/delivery/tasks/{self.id}"
        self.codes = p.order_path+"/delivery-code"
        with fixture_db() as db:
            db.execute("""INSERT INTO delivery_stop VALUES (%s,'Fixture house A','Fixture landmark',
                       'Fictional contact +1 202 555 0100')""",(self.id,))

    def send(self,client,path,data=None,key=None,version=None):
        response = post(client,path,{"expectedVersion":self.version if version is None else version,**(data or {})},key)
        if "version" in response.json():
            self.version = max(self.version,response.json()["version"])
        return response

    def assign(self,target=None,**kwargs):
        return self.send(self.manager,self.orders+"/assign",{"riderId":str(target or self.rider_id)},**kwargs)

    def pickup(self,from_rider=None):
        return self.send(self.rider,self.tasks+"/pickup",{"fromRiderId":from_rider,"received":True})

    def proof(self):
        return checked(self.customer.get(self.codes),200)

    def deliver(self,proof,**kwargs):
        return self.send(self.rider,self.tasks+"/deliver",{"proofId":proof["proofId"],"code":proof["code"]},**kwargs)

    def cash(self,amount=13000,ref=None,**kwargs):
        self.collection = ref or str(uuid4())
        return self.send(self.rider,self.tasks+"/collect",{"amountPaise":amount,"collectionRef":self.collection},**kwargs)

    def handover(self,amount=12000,ref=None,**kwargs):
        return self.send(self.manager,self.orders+"/handover",{"collectionRef":self.collection,
                         "handoverRef":ref or str(uuid4()),"actualPaise":amount},**kwargs)


def demo():
    order = DeliveryOrder("+12025550190")
    checked(order.assign(),200)
    checked(order.pickup(),200)
    previous_id, previous = order.rider_id, order.rider
    order.rider_id, order.rider = staff(order.packed.b,"rider")
    checked(order.assign(),200)
    checked(previous.get(order.tasks),404)
    checked(order.pickup(str(previous_id)),200)
    checked(order.send(order.customer,order.codes),200)
    proof = order.proof()  # never print the code
    version = order.version
    checked(order.cash(key="physical-cash"),200)
    checked(order.cash(ref=order.collection,key="physical-cash",version=version),200)
    wrong = "111111" if proof["code"]!="111111" else "222222"
    checked(order.deliver({**proof,"code":wrong}),409)
    failed = checked(order.customer.get(order.packed.order_path),200)
    if (failed["state"],failed["payment"],failed["outstandingPaise"])!=("dispatched","collected",0):
        raise AssertionError("Failed proof must preserve custody and actual cash")
    print("Former rider denied. Failed proof: undelivered, 13000 paise collected, no recollection.")
    checked(order.send(order.manager,order.orders+"/reattempt"),200)
    version = order.version
    delivered = checked(order.deliver(proof,key="handover-proof"),200)
    if checked(order.deliver(proof,key="handover-proof",version=version),200)!=delivered:
        raise AssertionError("Delivery replay changed the result")
    checked(order.handover(),200)
    entry = checked(order.manager.get(order.orders+"/cash"),200)["collections"][0]
    if (entry["collectedPaise"],entry["acknowledgedPaise"],entry["differencePaise"])!=(13000,12000,1000):
        raise AssertionError("Receipt does not reconcile")
    print("Delivered once. Manager physically received 12000 paise; 1000 paise still held by rider.")


if __name__=="__main__":
    demo()
