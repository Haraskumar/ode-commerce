import unittest
from uuid import uuid4

from django.db import connection
from django.test import Client, override_settings

from . import vendor
from .fixture import Basket, fixture_db, insert
from .lock_fixture import observe_overlap
from .packing_fixture import checked, staff
from .vendor_fixture import OFFERS, Shop


class VendorAvailabilityTests(unittest.TestCase):
    def setUp(self):
        self.shop = Shop()

    def test_projection_and_visibility(self):
        other = Shop()
        own = Basket(prepare_cart=False)
        with fixture_db() as db:
            product = insert(db, "product", label="Another pack")
            sku = insert(db, "sku", product_id=product, pack="2 units", requires_expiry=False)
            second = insert(db, "offer", sku_id=sku, seller_id=self.shop.seller,
                            unit_paise=8100, eligible=False)
        ids = []
        params = {"limit": 1}
        for _ in range(2):
            page = checked(self.shop.client.get(OFFERS, params), 200)
            item, = page["offers"]
            self.assertEqual(set(item), {"offerId","sellerId","seller","name","pack","unitPaise",
                                         "indicativeQuantity","version"})
            self.assertEqual((item["indicativeQuantity"], item["version"]), (None, 0))
            ids.append(item["offerId"])
            params["after"] = page["next"]
        self.assertEqual(set(ids), {str(self.shop.offer), str(second)})
        self.assertIsNone(params["after"])
        for foreign in (other.offer, own.offer, uuid4()):
            self.assertEqual(checked(self.shop.report(0, 4, offer=foreign), 404), {"error":"not_found"})
        checked(Client().get(OFFERS, HTTP_X_VENDOR_ID=str(self.shop.actor)), 401)
        checked(staff(own, "manager")[1].get(OFFERS), 403)
        with override_settings(M2_ALLOW_SYNTHETIC_STAFF=False):
            checked(self.shop.client.get(OFFERS), 401)
        checked(self.shop.report(0, 4), 200)
        checked(Client().get(f"/v1/catalogue/{self.shop.offer}", {"siteId":own.site}), 404)

    def test_updates_retries_and_revocation(self):
        shop = self.shop
        a = checked(shop.report(0, 3), 200)
        checked(shop.report(0, 5, "stale"), 409)
        checked(shop.report(0, 4), 409)
        checked(shop.report(1, 0, "sold-out"), 200)
        self.assertEqual(checked(shop.report(0, 3), 200), a)
        current, = checked(shop.client.get(OFFERS), 200)["offers"]
        self.assertEqual((current["version"],current["indicativeQuantity"],current["unitPaise"]), (2,0,7500))
        with fixture_db() as db:
            events = db.execute("""SELECT actor_id,grant_id,quantity FROM vendor_availability_event
                                   WHERE offer_id=%s ORDER BY version""", (shop.offer,)).fetchall()
            self.assertEqual(events, [(shop.actor,shop.grant,3),(shop.actor,shop.grant,0)])
            db.execute("UPDATE offer SET listed=false WHERE id=%s", (shop.offer,))
        checked(shop.report(0, 3), 404)
        self.assertEqual(checked(shop.client.get(OFFERS), 200)["offers"], [])
        with fixture_db() as db:
            db.execute("UPDATE offer SET listed=true WHERE id=%s", (shop.offer,))
            db.execute("UPDATE vendor_grant SET ended_at=now() WHERE id=%s", (shop.grant,))
        checked(shop.report(0, 3), 403)
        checked(shop.client.get(OFFERS), 403)

    def test_input_and_authority_boundaries(self):
        shop = self.shop
        for expected, qty in ((-1,0),(0,-1),(True,2),(0,False),(0,2**31)):
            checked(shop.report(expected, qty), 400)
        for field in ("unitPaise","feeEligible","sellerId","state"):
            checked(shop.report(0, 1, **{field:1}), 400)
        checked(shop.report(0, 1, ""), 400)
        with fixture_db() as db:
            db.execute("UPDATE principal SET enabled=false WHERE id=%s", (shop.actor,))
        checked(shop.report(0, 1), 403)

    def test_runtime_cannot_administer_grants_or_rewrite_reports(self):
        with connection.cursor() as cur:
            cur.execute("""SELECT has_table_privilege(current_user,'vendor_grant','SELECT'),
                              has_table_privilege(current_user,'vendor_grant','INSERT'),
                              has_table_privilege(current_user,'vendor_availability_event','UPDATE'),
                              has_table_privilege(current_user,'vendor_availability_event','DELETE'),
                              has_column_privilege(current_user,'offer','unit_paise','UPDATE')""")
            self.assertEqual(cur.fetchone(), (False, False, False, False, False))
            cur.execute("SELECT * FROM m4_lock_vendor_offer(%s,%s)", (Shop().offer, self.shop.actor))
            self.assertIsNone(cur.fetchone())

    def test_overlapping_reports(self):
        shop = self.shop
        def first_report():
            return shop.report(0, 1)
        lead, stale = observe_overlap(self, vendor, "locked_offer", first_report,
                                      lambda: shop.report(0, 9, "rival"))
        checked(lead, 200)
        self.assertEqual(checked(stale, 409)["error"], "refresh_availability")
        def sell_out():
            return shop.report(1, 0, "sold-out")
        lead, retry = observe_overlap(self, vendor, "locked_offer", sell_out, sell_out)
        self.assertEqual(checked(lead, 200), checked(retry, 200))
        with fixture_db() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM vendor_availability_event WHERE offer_id=%s",
                                        (shop.offer,)).fetchone()[0], 2)

    def test_revocation_waits_for_live_command(self):
        shop = self.shop

        def revoke():
            with fixture_db() as db:
                db.execute("UPDATE vendor_grant SET ended_at=now() WHERE id=%s", (shop.grant,))

        accepted, _ = observe_overlap(self, vendor, "locked_offer", lambda: shop.report(0, 1), revoke)
        checked(accepted, 200)
        checked(shop.report(0, 1), 403)
