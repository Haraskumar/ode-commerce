"""Fictional shop grants and offers for the disposable local request harness."""
from django.test import Client

from .fixture import NOW, fixture_db, insert
from .packing_fixture import checked
from .urls import SyntheticStaff

OFFERS = "/v1/vendor/offers"


class Shop:
    def __init__(self, *, label="Fixture shop", sku=None, price=7500):
        with fixture_db() as db:
            self.actor = insert(db, "principal", enabled=True)
            self.seller = insert(db, "seller", label=label, own_stock=False)
            self.grant = insert(db, "vendor_grant", principal_id=self.actor, seller_id=self.seller)
            if sku is None:
                product = insert(db, "product", label="Fixture partner pack")
                sku = insert(db, "sku", product_id=product, pack="1 unit", requires_expiry=False)
            self.sku = sku
            self.offer = insert(db, "offer", sku_id=sku, seller_id=self.seller, unit_paise=price,
                                eligible=True)
        self.client = Client(**{"ode.staff_actor": SyntheticStaff(self.actor), "ode.clock": lambda: NOW})

    def report(self, expected, quantity, key="report", *, offer=None, **extra):
        return self.client.put(f"{OFFERS}/{offer or self.offer}/availability",
                               {"expectedVersion": expected, "indicativeQuantity": quantity, **extra},
                               content_type="application/json", HTTP_IDEMPOTENCY_KEY=key)


def demo():
    shop, other = Shop(), Shop()
    before = checked(shop.client.get(OFFERS), 200)["offers"]
    if len(before) != 1 or before[0]["indicativeQuantity"] is not None:
        raise RuntimeError("Expected one unreported own offer")
    first = checked(shop.report(0, 2), 200)
    checked(shop.report(1, 0, "sold-out"), 200)
    if checked(shop.report(0, 2), 200) != first:
        raise RuntimeError("Lost-response replay changed acknowledgement")
    checked(other.report(2, 3, offer=shop.offer), 404)
    latest = checked(shop.client.get(OFFERS), 200)["offers"][0]
    if (latest["version"], latest["indicativeQuantity"], latest["unitPaise"]) != (2, 0, 7500):
        raise RuntimeError("Unexpected final offer")
    print("Shop reported two units, then sold out. Retry preserved zero at version 2;"
          " price unchanged at 7500 paise. Other shop denied (404).")


if __name__ == "__main__":
    demo()
