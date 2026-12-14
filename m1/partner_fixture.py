"""Fictional route configuration and physically checked units, independent of shop reports."""
from django.test import Client

from .fixture import Basket, NOW, fixture_db
from .packing_fixture import checked, post
from .urls import SyntheticActor
from .vendor_fixture import Shop


class PartnerJourney:
    def __init__(self):
        self.site = Basket(prepare_cart=False)
        self.shop = Shop()
        with fixture_db() as db:
            db.execute("INSERT INTO partner_site VALUES (%s,%s,true,12,4)", (self.site.site,self.shop.seller))
            db.execute("INSERT INTO partner_verified_stock VALUES (%s,1)", (self.shop.offer,))
        self.buyer = self.customer(self.site)

    @staticmethod
    def customer(basket):
        return Client(**{"ode.synthetic_actor":SyntheticActor(basket.actor),"ode.clock":lambda:NOW})

    def browse(self, **params):
        return self.buyer.get("/v1/catalogue", {"source":"partner","siteId":self.site.site,**params})

    def cart(self, buyer):
        return checked(post(buyer,"/v1/carts",{"siteId":str(self.site.site)}),201)

    def add(self, buyer, cart, offer=None, qty=1):
        return post(buyer,f"/v1/carts/{cart['cartId']}/items",{"offerId":str(offer or self.shop.offer),
                    "quantity":qty,"cartVersion":cart["cartVersion"]})

    def quote(self, buyer, cart):
        return post(buyer,"/v1/quotes",{"cartId":cart["cartId"],"cartVersion":cart["cartVersion"],
                                        "delivery":"immediate","locality":"synthetic-ode"})

    def submit(self, buyer, quote, key):
        return post(buyer,"/v1/orders",{"quoteId":quote["quoteId"],"cartVersion":quote["cartVersion"],
                                       "method":"cod"},key)

    def order(self, buyer):
        cart = checked(self.add(buyer,self.cart(buyer)),200)
        quote = checked(self.quote(buyer,cart),201)
        return quote, checked(self.submit(buyer,quote,quote["quoteId"]),201)

    def reply(self, order, *, shop=None, op="accept", version=1, minutes=7, key=None):
        fields = {"prepMinutes":minutes} if op=="accept" else {}
        return post((shop or self.shop).client,f"/v1/vendor/requests/{order}/{op}",
                    {"expectedVersion":version,**fields},key or order)


def demo():
    j = PartnerJourney()
    checked(j.shop.report(0,2),200)
    item, = checked(j.browse(),200)["items"]
    print("Shop offer:",item["unitPaise"],"paise; provisional; quoted prep estimate:",item["prepEstimateMinutes"],"min")
    q, one = j.order(j.buyer)
    other = j.customer(Basket(prepare_cart=False))
    _, two = j.order(other)
    if checked(j.submit(j.buyer,q,q["quoteId"]),200) != one:
        raise AssertionError("Checkout replay changed receipt")
    win = checked(j.reply(one["orderId"]),200)
    held = checked(j.reply(two["orderId"]),409)
    if (one["state"],one["payablePaise"],win["state"],held["partnerState"]) != (
            "received",9500,"confirmed","stock_shortage"):
        raise AssertionError("Unexpected partner results")
    print("Two COD receipts, 9500 paise each. One verified unit claimed; second order held for site manager.")
    print("Customer sees revised delivery estimate:",win["deliveryEstimate"],"; no payment taken.")


if __name__ == "__main__":
    demo()
