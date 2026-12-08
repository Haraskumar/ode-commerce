"""Synthetic fixtures only; invoked by the fresh-cluster runner, never from HTTP."""
import os
from contextlib import closing, contextmanager
from datetime import datetime, timedelta

import django
import psycopg
from psycopg.types.json import Jsonb

django.setup()
from django.db import connection, transaction
from django.test import Client

from .checkout import IST, POLICY, first, live_items, make_terms
from .identity import LOGIN, mailbox
from .urls import LocalSessionChannel, SyntheticActor

NOW = datetime(2026, 12, 8, 12, tzinfo=IST)


@contextmanager
def fixture_db():
    with closing(psycopg.connect(host="127.0.0.1", port=os.environ["ODE_M1_PORT"], dbname="ode_m1_test",
                                 user="ode_fixture", password=os.environ["ODE_M1_FIXTURE_PASSWORD"])) as db:
        # Also close when a deliberately invalid deferred FK fails during commit.
        with db.transaction():
            yield db


def insert(db, table, **fields):
    # Identifiers are fixture source constants, not user input.
    cols = ", ".join(fields)
    binds = ", ".join(["%s"] * len(fields))
    return db.execute(f"INSERT INTO {table} ({cols}) VALUES ({binds}) RETURNING id",
                      tuple(fields.values())).fetchone()[0]


class Basket:
    def __init__(self, qty=1, stock=1, *, prepare_cart=True):
        with fixture_db() as db:
            self.actor = insert(db, "principal", enabled=True)
            self.customer = insert(db, "customer", principal_id=self.actor)
            self.zone = insert(db, "zone", active=True)
            self.seller = insert(db, "seller", label="Fixture ODE", own_stock=True)
            self.site = insert(db, "site", zone_id=self.zone, seller_id=self.seller)
            product = insert(db, "product", label="Fixture pack", category="Essentials",
                             brand="Fixture", aliases=["sabun", "soap"],
                             names=Jsonb({"gu": "સાબુ", "hi": "साबुन"}))
            sku = insert(db, "sku", product_id=product, pack="1 unit", requires_expiry=True)
            self.offer = insert(db, "offer", sku_id=sku, seller_id=self.seller, unit_paise=12000,
                                mrp_paise=13000, eligible=True)
            self.lot = insert(db, "lot", offer_id=self.offer, site_id=self.site,
                              expiry=NOW.date(), cleared=stock)
            self.slot = insert(db, "slot", zone_id=self.zone, starts_at=NOW,
                               ends_at=NOW + timedelta(hours=1), capacity=5)
            self.policy = db.execute("""INSERT INTO policy(version) VALUES (%s)
                ON CONFLICT(version) DO UPDATE SET version=excluded.version RETURNING id""", (POLICY,)).fetchone()[0]
        self.qty = qty
        if prepare_cart:
            self.cart, self.quote = self.new_cart()

    def new_cart(self, customer=None):
        customer = customer or self.customer
        with fixture_db() as db:
            cart = insert(db, "cart", customer_id=customer, site_id=self.site, version=2)
            db.execute("INSERT INTO cart_item VALUES (%s,%s,%s)", (cart, self.offer, self.qty))
        return cart, self.new_quote(cart, customer)

    def new_quote(self, cart, customer, eta=None):
        with transaction.atomic(), connection.cursor() as cursor:
            slot = first(cursor, "SELECT starts_at, ends_at FROM slot WHERE id=%s", (self.slot,))
            terms = make_terms(live_items(cursor, cart), POLICY, slot)
        with fixture_db() as db:
            return insert(db, "quote", customer_id=customer, cart_id=cart, cart_version=2,
                          slot_id=self.slot, site_id=self.site, zone_id=self.zone,
                          policy_id=self.policy, terms=Jsonb(terms),
                          locality="synthetic-ode", eta=eta or NOW + timedelta(minutes=20),
                          expires_at=NOW + timedelta(minutes=5))

    def post(self, key="fixture-submit", quote=None, actor=None, **changes):
        data = {"quoteId": str(quote or self.quote), "cartVersion": 2, "method": "cod", **changes}
        return Client().post("/v1/orders", data, content_type="application/json",
                             headers={"Idempotency-Key": key},
                             **{"ode.synthetic_actor": SyntheticActor(actor or self.actor),
                                "ode.clock": lambda: NOW})


def demo():
    basket = Basket(prepare_cart=False)
    client = Client(**{"ode.local_session": LocalSessionChannel(), "ode.clock": lambda: NOW})

    def show(response, expected):
        print(response.status_code, response.json())
        if response.status_code != expected:
            raise RuntimeError("Unexpected demo result")
        return response.json()

    phone = "+12025550100"
    challenge = show(client.post("/v1/auth/customer/challenges", {"purpose": LOGIN, "phone": phone},
                                 content_type="application/json"), 202)
    show(client.post("/v1/auth/customer/verify",
                     {**challenge, "code": mailbox.take(phone, challenge["challengeId"])},
                     content_type="application/json"), 200)
    catalogue = show(client.get("/v1/catalogue", {"siteId": str(basket.site)}), 200)
    cart = show(client.post("/v1/carts", {"siteId": str(basket.site)}, content_type="application/json"), 201)
    cart = show(client.post(f"/v1/carts/{cart['cartId']}/items",
                            {"offerId": catalogue["items"][0]["offerId"], "quantity": 1,
                             "cartVersion": cart["cartVersion"]}, content_type="application/json"), 200)
    quote = show(client.post("/v1/quotes", {"cartId": cart["cartId"], "cartVersion": cart["cartVersion"],
                            "delivery": "immediate", "locality": "synthetic-ode"}, content_type="application/json"), 201)
    order = {"quoteId": quote["quoteId"], "cartVersion": quote["cartVersion"], "method": "cod"}
    results = [show(client.post("/v1/orders", order, content_type="application/json",
                                HTTP_IDEMPOTENCY_KEY="demo-submit"), expected) for expected in (201, 200)]
    if results[0] != results[1]:
        raise RuntimeError("Lost-response retry changed the result")
    with fixture_db() as db:
        counts = db.execute("""
            SELECT (SELECT count(*) FROM purchase WHERE slot_id=s.id),
                   (SELECT sum(held) FROM lot WHERE site_id=%s), s.booked,
                   (SELECT count(*) FROM reservation r JOIN lot l ON l.id=r.lot_id WHERE l.site_id=%s)
            FROM slot s WHERE s.id=%s
        """, (basket.site, basket.site, basket.slot)).fetchone()
    print("Purchases, held units, slot bookings, reservation rows:", counts)
    if counts != (1, 1, 1, 1):
        raise RuntimeError("Unexpected durable checkout effects")
    show(client.get("/v1/orders/" + results[0]["orderId"]), 200)
    show(client.post("/v1/auth/logout", {}, content_type="application/json"), 200)
    show(client.get("/v1/orders/" + results[0]["orderId"]), 401)


if __name__ == "__main__":
    demo()
