"""Actual loopback TLS with isolated cookie jars. No fixture staff injection or secret output."""
from http.client import HTTPSConnection
from http.cookies import SimpleCookie
import json
import secrets
import ssl
import time
from uuid import uuid4
from datetime import timedelta
from unittest.mock import patch

import pyotp
from django.utils import timezone

from django.test import Client

from . import workforce_admin
from .fixture import Basket, NOW
from .identity import LOGIN, mailbox
from .packing_fixture import checked, post
from .urls import LocalSessionChannel
from .web_config import AUTHORITY, COOKIE, ORIGIN, WORKFORCE_COOKIE

AUTH = "/v1/workforce/"


class SmokeDevice:
    """Issue fresh test-device counters without racing a real HTTPS round trip."""
    def __init__(self, auth):
        self.auth = auth
        self.last = -1

    def next_code(self):
        # A previous-window code can already be two steps old at verification.
        # Start at current, then wait if a third action would exceed +1.
        deadline = time.monotonic()+self.auth.interval+1
        now = self.auth.timecode(timezone.now())
        while self.last > now:
            if time.monotonic() >= deadline:
                raise RuntimeError("test device clock did not advance")
            time.sleep(0.25)
            now = self.auth.timecode(timezone.now())
        self.last = max(now,self.last+1)
        return self.auth.generate_otp(self.last)


class Browser:
    def __init__(self,context):
        self.context = context
        self.cookies = {}

    def request(self,path,data=None,*,method="POST",status=200,key=None):
        headers = {"Origin":ORIGIN}
        if data is not None:
            headers.update({"X-CSRFToken":self.request(AUTH+"csrf")["csrfToken"],
                            "Content-Type":"application/json","Idempotency-Key":key or str(uuid4())})
        headers["Cookie"] = "; ".join(f"{k}={v}" for k,v in self.cookies.items())
        conn = HTTPSConnection(AUTHORITY,context=self.context,timeout=10)
        try:
            conn.request("GET" if data is None else method,path,None if data is None else json.dumps(data),headers)
            response = conn.getresponse()
            if response.status!=status or "no-store" not in response.getheader("Cache-Control",""):
                raise AssertionError(f"Expected protected HTTP {status}, got {response.status}")
            for name,header in response.getheaders():
                if name.lower()=="set-cookie":
                    for k,v in SimpleCookie(header).items():
                        if not v["secure"] or not v["httponly"] or v["samesite"]!="Strict" or v["domain"]:
                            raise AssertionError("Unsafe workforce cookie")
                        self.cookies[k] = v.value
            return json.loads(response.read())
        finally:
            conn.close()

    def onboard(self, login, invitation):
        self.login = login
        self.password = secrets.token_urlsafe(32)
        result = self.request(AUTH+"activate",{"login":login,"password":self.password,"invitation":invitation})
        self.auth = pyotp.parse_uri(result["provisioningUri"])
        self.request("/v1/vendor/offers",status=401)
        device = SmokeDevice(self.auth)
        self.request(AUTH+"confirm",{"code":device.next_code()})
        self.request(AUTH+"logout",{})
        self.request(AUTH+"login",{"login":login,"password":self.password,"code":device.next_code()})
        return self.request(AUTH+"session")["principalId"]


def run(journey,other,cert):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=str(cert))
    owner = Browser(context)
    token = secrets.token_urlsafe(32)
    workforce_admin.bootstrap("owner",token)
    owner.onboard("owner",token)

    # The HTTPS sign-in may just have consumed the next counter.
    owner_time = timezone.now()+timedelta(seconds=30)
    def manage(action,login,**params):
        nonlocal owner_time
        owner_time += timedelta(seconds=30)
        # Only advance the console fixture clock; the HTTPS server uses its own real clock.
        with patch("m1.workforce_factor.verification_time",return_value=owner_time):
            return workforce_admin.manage(owner.login,owner.password,owner.auth.at(owner_time),action,login,**params)

    def onboard(login,role,scope):
        invitation = secrets.token_urlsafe(32)
        actor = manage("create",login,invitation=invitation)
        manage("grant",login,role=role,scope=scope)
        client = Browser(context)
        if client.onboard(login,invitation)!=str(actor):
            raise AssertionError("Authenticated principal mismatch")
        return client,str(actor)

    a,_ = onboard("shop-a","vendor",journey.shop.seller)
    b,_ = onboard("shop-b","vendor",other.seller)
    manager,_ = onboard("manager","manager",journey.site.site)
    rider,rider_id = onboard("rider","rider",journey.site.site)

    def order(vendor,shop):
        offer, = vendor.request("/v1/vendor/offers")["offers"]
        if offer["sellerId"]!=str(shop.seller):
            raise AssertionError("Incorrect vendor scope")
        vendor.request("/v1/vendor/offers/"+str(shop.offer)+"/availability",
                       {"expectedVersion":0,"indicativeQuantity":1},method="PUT")
        buyer = journey.buyer
        cart = checked(journey.add(buyer,journey.cart(buyer),offer=shop.offer),200)
        quote = checked(journey.quote(buyer,cart),201)
        return checked(journey.submit(buyer,quote,quote["quoteId"]),201)["orderId"]

    order_a,order_b = order(a,journey.shop),order(b,other)
    vendor_path = "/v1/vendor/requests/"
    accept = {"expectedVersion":1,"prepMinutes":7}
    for vendor,own,foreign in ((a,order_a,order_b),(b,order_b,order_a)):
        request, = vendor.request("/v1/vendor/requests")["requests"]
        if request["orderId"]!=own:
            raise AssertionError("Foreign vendor projection")
        vendor.request(vendor_path+foreign+"/accept",accept,status=404)
        vendor.request(vendor_path+own+"/accept",accept,key="accept")
    a.request(vendor_path+order_a+"/ready",{"offerId":str(journey.shop.offer),"quantity":1,
                                           "expectedVersion":2,"packedAndChecked":True})
    orders,tasks = "/v1/staff/delivery/orders/","/v1/staff/delivery/tasks/"
    manager.request(orders+order_a)
    foreign = checked(Basket().post(),201)["orderId"]
    manager.request("/v1/staff/packing/orders/"+foreign,status=404)
    rider.request(orders+order_a,status=403)
    rider.request(tasks+order_a,status=404)
    manager.request(orders+order_a+"/assign",{"expectedVersion":3,"riderId":rider_id})
    detail = rider.request(AUTH+"tasks/"+order_a)
    if detail["seenAt"] or detail["shopReleased"] or "address" in detail:
        raise AssertionError("Incorrect pickup visibility")
    seen = {"expectedVersion":detail["version"], "assignmentVersion":detail["assignmentVersion"]}
    for _ in range(2):
        rider.request(tasks+order_a+"/seen",seen,key="seen")
    current = rider.request(AUTH+"tasks/"+order_a)
    board = next(o for o in manager.request(AUTH+"board")["orders"] if o["orderId"]==order_a)
    if not current["seenAt"] or current["seenAt"] != board["riderSeenAt"] or current["version"] != detail["version"]:
        raise AssertionError("Missing acknowledgement or changed fulfilment")
    rider.request(tasks+order_a)
    rider.request(tasks+order_b,status=404)
    if [o["orderId"] for o in rider.request("/v1/staff/delivery/tasks")["orders"]]!=[order_a]:
        raise AssertionError("Unexpected rider queue")

    channel = LocalSessionChannel()
    buyer = Client(REMOTE_ADDR="127.0.0.25",**{"ode.local_session":channel,"ode.clock":lambda:NOW})
    phone = "+12025550199"
    challenge = checked(post(buyer,"/v1/auth/customer/challenges",{"phone":phone,"purpose":LOGIN}),202)
    checked(post(buyer,"/v1/auth/customer/verify",{**challenge,"code":mailbox.take(phone,challenge["challengeId"])}),200)
    stranger = Browser(context)
    for name in (COOKIE,WORKFORCE_COOKIE):
        stranger.cookies = {name:channel.grant.token}
        stranger.request("/v1/vendor/offers",status=401)
    a.request(vendor_path+order_a+"/accept",accept,key="accept")
    manage("revoke","shop-a",role="vendor",scope=journey.shop.seller)
    a.request(vendor_path+order_a+"/accept",accept,key="accept",status=401)
    a.request("/v1/vendor/requests",status=401)
    manage("suspend","rider")
    rider.request(AUTH+"tasks/"+order_a,status=401)
    rider.request("/v1/staff/delivery/tasks",status=401)
    rider.request(tasks+order_a+"/seen",seen,key="seen",status=401)
    rider.request(tasks+order_a,status=401)
    b.request("/v1/vendor/offers")
    print("PASS loopback HTTPS: owner, two isolated vendors, site manager, assigned rider; "
          "customer denied, grant retry and suspended rider denied.")
