"""Verified fictional customer and local staff. Every operational step uses its HTTP command."""
from uuid import uuid4

from django.test import Client

from .fixture import NOW, fixture_db
from .identity import LOGIN, mailbox
from .packing_fixture import checked, post, staff
from .partner_fixture import PartnerJourney
from .urls import LocalSessionChannel


def journey(*, addressed=True):
    j = PartnerJourney()
    buyer = Client(REMOTE_ADDR="127.0.0.23", **{"ode.local_session":LocalSessionChannel(),"ode.clock":lambda:NOW})
    phone = "+12025550195"
    challenge = checked(post(buyer,"/v1/auth/customer/challenges",{"phone":phone,"purpose":LOGIN}),202)
    checked(post(buyer,"/v1/auth/customer/verify",{**challenge,"code":mailbox.take(phone,challenge["challengeId"])}),200)
    checked(j.shop.report(0,1),200)
    if addressed:
        addr = str(uuid4())
        saved = checked(buyer.put("/v1/addresses/"+addr,{"address":"Fixture doorstep C","locality":"synthetic-ode",
            "landmark":"Fixture garden","contact":"Use the bell","siteId":str(j.site.site),
            "saved":False,"expectedVersion":0},content_type="application/json"),200)
        cart = checked(j.add(buyer,j.cart(buyer)),200)
        quote = checked(post(buyer,"/v1/address-quotes",{"cartId":cart["cartId"],"cartVersion":cart["cartVersion"],
                        "delivery":"immediate","locality":"synthetic-ode","addressId":addr,"addressVersion":saved["version"]}),201)
        received = checked(j.submit(buyer,quote,"addressed-demo"),201)
    else:
        _, received = j.order(buyer)  # Historical 0016 upgrade rehearsal only.
    order = received["orderId"]
    checked(j.reply(order),200)
    manager = staff(j.site,"manager")[1]
    rider_id,rider = staff(j.site,"rider")
    version = 2
    shop = "/v1/vendor/requests/"+order
    orders = "/v1/staff/delivery/orders/"+order
    tasks = "/v1/staff/delivery/tasks/"+order
    customer = "/v1/orders/"+order
    unit = {"offerId":str(j.shop.offer),"quantity":1}

    def send(client,path,data,status=200,retry=False):
        nonlocal version
        key = str(uuid4())
        body = {"expectedVersion":version,**data}
        result = checked(post(client,path,body,key),status)
        if retry and checked(post(client,path,body,key),status)!=result:
            raise AssertionError("Lost-response retry changed its result")
        version = result["version"]
        return result

    send(j.shop.client,shop+"/ready",{**unit,"packedAndChecked":True},retry=True)
    send(manager,orders+"/assign",{"riderId":str(rider_id)})
    send(j.shop.client,shop+"/collection",{**unit,"riderId":str(rider_id),"handedOver":True},retry=True)
    send(rider,tasks+"/shop-pickup",{**unit,"received":True},retry=True)
    if addressed and checked(rider.get(tasks),200).get("address")!="Fixture doorstep C":
        raise AssertionError("Missing checkout destination")
    proof = checked(buyer.get(customer+"/delivery-code"),200)
    valid = {"proofId":proof["proofId"],"code":proof["code"]}
    if send(rider,tasks+"/deliver",valid,409)["error"]!="payment_due":
        raise AssertionError("Proof must not settle COD")
    ref = str(uuid4())
    send(rider,tasks+"/collect",{"collectionRef":ref,"amountPaise":9500},retry=True)
    wrong = "000000" if valid["code"]!="000000" else "111111"
    send(rider,tasks+"/deliver",{**valid,"code":wrong},409,retry=True)
    failed = checked(buyer.get(customer),200)
    if (failed["state"],failed["payment"],failed["deliveryTask"])!=("dispatched","collected","failed"):
        raise AssertionError("Failed handover lost custody or actual cash")
    send(manager,orders+"/reattempt",{})
    send(rider,tasks+"/deliver",valid,retry=True)
    send(manager,orders+"/handover",{"collectionRef":ref,"handoverRef":str(uuid4()),"actualPaise":9000},retry=True)
    checked(rider.get(tasks),404)
    entry, = checked(manager.get(orders+"/cash"),200)["collections"]
    result = checked(buyer.get(customer),200)
    with fixture_db() as db:
        facts = db.execute("""SELECT (SELECT count(*) FROM packing WHERE order_id=%s),
            (SELECT count(*) FROM shop_release WHERE order_id=%s),
            (SELECT count(*) FROM delivery_event WHERE order_id=%s AND reason='shop_pickup'),
            (SELECT count(*) FROM cod_collection WHERE order_id=%s),
            (SELECT count(*) FROM cash_ack WHERE collection_ref=%s)""",(order,order,order,order,ref)).fetchone()
    if facts!=(0,1,1,1,1) or result["state"]!="delivered" or result["sellerId"]!=str(j.shop.seller):
        raise AssertionError("Unexpected custody, money or seller facts")
    amounts = entry["collectedPaise"],entry["acknowledgedPaise"],entry["heldPaise"]
    if amounts!=(9500,9000,500):
        raise AssertionError("Cash ledger failed to reconcile")
    return amounts


if __name__=="__main__":
    collected,actual,held = journey()
    print(f"Direct shop pickup, no godown stop. Failed proof then delivered once; "
          f"{collected} paise collected, {actual} acknowledged, {held} still held.")
