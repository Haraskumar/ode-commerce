"""Private pipe for a disposable smoke run. No listener, OTP or session credential on the pipe."""
import sys
from datetime import timedelta
from uuid import UUID, uuid4

from django.test import Client

from .fixture import NOW
from .identity import LOGIN, mailbox
from .packing_fixture import checked, post
from .urls import LocalSessionChannel, SyntheticStaff
from .web_config import DEMO_PHONE


def run(actor, other_actor, manager_id, rider_id, offer, amount, extra):
    clock = lambda: NOW + timedelta(minutes=1)
    def staff(key):
        return Client(**{"ode.clock":clock,"ode.staff_actor":SyntheticStaff(UUID(key))})
    vendor, other, manager, rider = map(staff,(actor,other_actor,manager_id,rider_id))
    order = str(UUID(input()))
    shop = "/v1/vendor/requests/"+order
    orders = "/v1/staff/delivery/orders/"+order
    tasks = "/v1/staff/delivery/tasks/"+order
    version = 1
    items = sorted([{"offerId":offer,"quantity":2},{"offerId":extra,"quantity":1}],key=lambda i:i["offerId"])
    unit = {"items":items}
    def send(client, path, data):
        nonlocal version
        result = checked(post(client,path,{"expectedVersion":version,**data}),200)
        version = result["version"]
        return result
    checked(post(other,shop+"/accept",{"expectedVersion":1,"prepMinutes":7}),404)
    send(vendor,shop+"/accept",{"prepMinutes":7})
    send(vendor,shop+"/ready",unit | {"packedAndChecked":True})
    send(manager,orders+"/assign",{"riderId":rider_id})
    pickup = checked(rider.get(tasks),200)
    if [(i["offerId"],i["quantity"]) for i in pickup["items"]]!=[(i["offerId"],i["quantity"]) for i in items] or "address" in pickup:
        raise AssertionError("Incorrect shop pickup projection")
    send(vendor,shop+"/collection",unit | {"riderId":rider_id,"handedOver":True})
    send(rider,tasks+"/shop-pickup",unit | {"received":True})
    stop = checked(rider.get(tasks),200)
    if stop["address"]!="Fictional lane "+actor[:8] or stop["contact"]!="Knock twice":
        raise AssertionError("Wrong frozen doorstep destination")
    print("picked",flush=True)
    if input()!="proof-seen":
        raise AssertionError("Browser did not reach proof")
    # Re-read the same order's live proof through a verified session of the same
    # fictional customer; do not transport any code through console/files.
    buyer = Client(REMOTE_ADDR="127.0.0.23", **{"ode.local_session":LocalSessionChannel(),"ode.clock":clock})
    challenge = checked(post(buyer,"/v1/auth/customer/challenges",{"phone":DEMO_PHONE,"purpose":LOGIN}),202)
    checked(post(buyer,"/v1/auth/customer/verify",{**challenge,"code":mailbox.take(DEMO_PHONE,challenge["challengeId"])}),200)
    proof = checked(buyer.get("/v1/orders/"+order+"/delivery-code"),200)
    ref = str(uuid4())
    send(rider,tasks+"/collect",{"collectionRef":ref,"amountPaise":int(amount)})
    send(rider,tasks+"/deliver",{"proofId":proof["proofId"],"code":proof["code"]})
    send(manager,orders+"/handover",{"collectionRef":ref,"handoverRef":str(uuid4()),"actualPaise":int(amount)})
    entry, = checked(manager.get(orders+"/cash"),200)["collections"]
    if (entry["collectedPaise"],entry["acknowledgedPaise"],entry["heldPaise"]) != (int(amount),int(amount),0):
        raise AssertionError("Wrong order cash close")
    from django.db import connection
    with connection.cursor() as cur:
        cur.execute("""SELECT l.offer_id,c.qty,v.units FROM order_line l JOIN charge c ON c.line_id=l.id
                       JOIN partner_free_stock v ON v.offer_id=l.offer_id WHERE l.order_id=%s ORDER BY l.offer_id""",(order,))
        if [(str(o),q,n) for o,q,n in cur.fetchall()] != [(i["offerId"],i["quantity"],0) for i in items]:
            raise AssertionError("Physical quantities differ from the original purchase")
        cur.execute("""SELECT k.manifest=h.manifest AND h.manifest=t.pickup_manifest FROM shop_ready k
                    JOIN shop_release h USING(order_id) JOIN delivery_task t USING(order_id) WHERE k.order_id=%s""",(order,))
        if cur.fetchone()!=(True,):
            raise AssertionError("Custody manifests differ")
    checked(rider.get(tasks),404)
    print("delivered",flush=True)


if __name__=="__main__":
    run(*sys.argv[1:])
