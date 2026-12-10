"""Fictional in-process staff; all order/packing changes use the Django request boundary."""
from uuid import uuid4

from django.test import Client

from .fixture import Basket, NOW, fixture_db, insert
from .identity import LOGIN, mailbox
from .urls import LocalSessionChannel, SyntheticStaff

MANAGER = "/v1/staff/packing/orders"
PACKER = "/v1/staff/packing/tasks"
CHECKLIST = {"shelfChecked": True, "quantityChecked": True, "batchExpiryChecked": True,
             "conditionChecked": True, "labelApplied": True}


def staff(site, role, *, zone_wide=False):
    with fixture_db() as db:
        actor = insert(db, "principal", enabled=True)
        insert(db, "staff_grant", principal_id=actor, role=role, zone_id=site.zone,
               site_id=None if zone_wide else site.site)
    client = Client(**{"ode.staff_actor": SyntheticStaff(actor), "ode.clock": lambda: NOW})
    return actor, client


def post(client, path, data, key=None):
    return client.post(path, data, content_type="application/json",
                       HTTP_IDEMPOTENCY_KEY=key or str(uuid4()))


def checked(response, status):
    if response.status_code != status:
        raise AssertionError(f"Expected {status}, received {response.status_code}: {response.json().get('error')}")
    return response.json()


class PackingOrder:
    def __init__(self, phone, *, qty=1, stock=3, second_lot=False):
        self.b = Basket(stock=stock, prepare_cart=False)
        if second_lot:
            with fixture_db() as db:
                insert(db,"lot",offer_id=self.b.offer,site_id=self.b.site,cleared=1,expiry=NOW.date())
        self.customer = Client(REMOTE_ADDR="127.0.0.7", **{"ode.local_session": LocalSessionChannel(),
                                                            "ode.clock": lambda: NOW})
        challenge = checked(post(self.customer, "/v1/auth/customer/challenges",
                                 {"phone":phone,"purpose":LOGIN}), 202)
        checked(post(self.customer, "/v1/auth/customer/verify",
                     {**challenge,"code":mailbox.take(phone,challenge["challengeId"])}), 200)
        item = checked(self.customer.get("/v1/catalogue", {"siteId":self.b.site}),200)["items"][0]
        cart = checked(post(self.customer,"/v1/carts",{"siteId":str(self.b.site)}),201)
        cart = checked(post(self.customer,f"/v1/carts/{cart['cartId']}/items",
                            {"offerId":item["offerId"],"quantity":qty,"cartVersion":cart["cartVersion"]}),200)
        quote = checked(post(self.customer,"/v1/quotes",{"cartId":cart["cartId"],"cartVersion":cart["cartVersion"],
                            "delivery":"immediate","locality":"synthetic-ode"}),201)
        self.checkout = {"quoteId":quote["quoteId"],"cartVersion":quote["cartVersion"],"method":"cod"}
        self.received = checked(post(self.customer,"/v1/orders",self.checkout,"fixture-checkout"),201)
        self.id = self.received["orderId"]
        self.manager_id, self.manager = staff(self.b,"manager")
        self.packer_id, self.packer = staff(self.b,"packer")
        self.manager_path = f"{MANAGER}/{self.id}"
        self.task_path = f"{PACKER}/{self.id}"
        self.order_path = f"/v1/orders/{self.id}"

    def assign(self, version=1, target=None, key="fixture-assign"):
        return post(self.manager, self.manager_path+"/assign",
                    {"expectedVersion":version,"packerId":str(target or self.packer_id)},key)

    def pick(self, client, version, reservation):
        return post(client,self.task_path+"/pick",{"expectedVersion":version,"reservationId":reservation,
                                                  "binRef":"BIN-A"},"pick-"+reservation)

    def complete(self, client, version, key="fixture-complete"):
        return post(client,self.task_path+"/complete",{"expectedVersion":version,**CHECKLIST},key)

    def cancel(self, version, key="fixture-cancel"):
        return post(self.customer,self.order_path+"/cancel",{"expectedVersion":version},key)

    def counts(self):
        with fixture_db() as db:
            return db.execute("""SELECT p.state,p.fulfilment_version,b.cleared,b.held,s.booked,
                (SELECT count(*) FROM stock_issue i JOIN reservation r ON r.id=i.reservation_id
                 JOIN order_line l ON l.id=r.line_id WHERE l.order_id=p.id),
                (SELECT count(*) FROM packing_event e WHERE e.order_id=p.id)
                FROM purchase p JOIN slot s ON s.id=p.slot_id CROSS JOIN lot b WHERE p.id=%s AND b.id=%s""",
                              (self.id,self.b.lot)).fetchone()


def demo():
    order = PackingOrder("+12025550170")
    print("Checkout:", order.received["state"], order.received["payablePaise"], "paise due")
    checked(order.assign(),200)
    second, packer = staff(order.b,"packer")
    reassigned = checked(order.assign(2, second, "reassign"),200)
    checked(order.packer.get(order.task_path),404)
    print("Reassigned; former packer denied (404)")
    task = checked(packer.get(order.task_path),200)
    picked = checked(order.pick(packer,reassigned["version"],task["items"][0]["reservationId"]),200)
    result = checked(order.complete(packer,picked["version"]),200)
    if checked(order.complete(packer,picked["version"]),200) != result:
        raise RuntimeError("Completion retry changed the acknowledgement")
    if order.counts() != ("packed",5,2,0,1,1,4):
        raise RuntimeError("Unexpected stock, slot or audit effects")
    print("Packed; retry returned the same acknowledgement. One issue, four audit events. COD still due.")


if __name__ == "__main__":
    demo()
