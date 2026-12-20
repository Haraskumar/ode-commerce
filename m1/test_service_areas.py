"""N1C / F-10 tests: configurable Bayad/Ode service areas, disabled/unsupported
locality enforcement, cross-site isolation, saved-address safety and immutable order snapshots.
"""
from datetime import timedelta
import unittest
from uuid import uuid4

from django.conf import settings
from django.test import override_settings

from . import shopping
from .checkout import POLICY
from .fixture import NOW, fixture_db, insert
from .packing_fixture import checked
from .test_web import Browser
from .web_config import WEB_SETTINGS


BAYAD_LOCALITY = "Bayad, Aravalli, Gujarat"
ODE_LOCALITY = "Ode, Anand, Gujarat"


def make_site(locality: str, *, active: bool = True, price: int = 9500):
    with fixture_db() as db:
        zone = insert(db, "zone", active=active, locality=locality)
        seller = insert(db, "seller", label=f"Godown ({locality.split(',')[0]})", own_stock=True)
        site = insert(db, "site", zone_id=zone, seller_id=seller)
        insert(db, "slot", zone_id=zone, starts_at=NOW.replace(hour=6), ends_at=NOW.replace(hour=22), capacity=6)
        product = insert(db, "product", label="Rice")
        sku = insert(db, "sku", product_id=product, pack="1 kg", requires_expiry=False)
        offer = insert(db, "offer", sku_id=sku, seller_id=seller, unit_paise=price, eligible=True)
        insert(db, "lot", offer_id=offer, site_id=site, cleared=5)
        db.execute("""INSERT INTO policy(version) VALUES (%s)
            ON CONFLICT(version) DO UPDATE SET version=excluded.version""", (POLICY,))
    return {"zone": zone, "seller": seller, "site": site, "offer": offer, "locality": locality}


class ServiceAreaTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(override_settings(**WEB_SETTINGS, ODE_BROWSER_DEMO=True, ODE_DISPLAY_TEST_CODE=False))
        self.bayad = make_site(BAYAD_LOCALITY, price=9500)
        self.ode = make_site(ODE_LOCALITY, price=11000)
        self.a = Browser()

    def login(self, phone: str):
        self.a.login(phone)

    def save(self, site: dict, locality: str, *, address: str = "12, Main Road",
             contact: str = "Call at gate", saved: bool = True, addr_id: str | None = None,
             expected: int = 0, landmark: str = "Near temple"):
        target = addr_id or str(uuid4())
        resp = self.a.send("PUT", f"/v1/addresses/{target}", {
            "siteId": str(site["site"]), "locality": locality, "address": address,
            "landmark": landmark, "contact": contact, "saved": saved, "expectedVersion": expected,
        })
        return target, resp

    def test_site_endpoint_separates_identifier_and_display_and_handles_inactive(self):
        self.login("+12025550171")
        b = checked(self.a.get(f"/v1/site?siteId={self.bayad['site']}"), 200)
        self.assertTrue(b["active"])
        self.assertEqual(b["areas"], [{
            "id": BAYAD_LOCALITY, "locality": BAYAD_LOCALITY, "village": "Bayad",
            "district": "Aravalli", "state": "Gujarat", "label": "Bayad, Aravalli",
        }])
        o = checked(self.a.get(f"/v1/site?siteId={self.ode['site']}"), 200)
        self.assertEqual(o["areas"][0]["village"], "Ode")
        self.assertEqual(o["areas"][0]["district"], "Anand")
        # Legacy single-token fixture stays honest without inventing a district
        self.assertEqual(shopping.parse_area("synthetic-ode"), {
            "id": "synthetic-ode", "locality": "synthetic-ode", "village": "synthetic-ode",
            "district": "", "state": "", "label": "synthetic-ode",
        })
        # Missing site -> 404
        self.assertEqual(self.a.get(f"/v1/site?siteId={uuid4()}").status_code, 404)
        # Disabled zone -> active False, empty areas
        with fixture_db() as db:
            db.execute("UPDATE zone SET active=false WHERE id=%s", (self.ode["zone"],))
        off = checked(self.a.get(f"/v1/site?siteId={self.ode['site']}"), 200)
        self.assertEqual((off["active"], off["areas"]), (False, []))

    def test_unsupported_disabled_and_cross_site_localities_rejected(self):
        self.login("+12025550172")
        # Unsupported town rejected on Bayad
        _, resp = self.save(self.bayad, "Surat, Surat, Gujarat")
        self.assertEqual((resp.status_code, resp.json()["error"]), (409, "unserved_locality"))
        # Ode locality rejected on Bayad site
        _, resp = self.save(self.bayad, ODE_LOCALITY)
        self.assertEqual((resp.status_code, resp.json()["error"]), (409, "unserved_locality"))
        # Disable Bayad -> write, quote and checkout all fail
        addr_id, resp = self.save(self.bayad, BAYAD_LOCALITY)
        self.assertEqual(resp.status_code, 200)
        cart = checked(self.a.send("POST", "/v1/carts", {"siteId": str(self.bayad["site"])}), 201)
        cart = checked(self.a.send("POST", f"/v1/carts/{cart['cartId']}/items", {
            "offerId": str(self.bayad["offer"]), "quantity": 1, "cartVersion": 1,
        }), 200)
        quote = checked(self.a.send("POST", "/v1/address-quotes", {
            "cartId": cart["cartId"], "cartVersion": 2, "addressId": addr_id,
            "addressVersion": 1, "delivery": "immediate", "locality": BAYAD_LOCALITY,
        }), 201)
        with fixture_db() as db:
            db.execute("UPDATE zone SET active=false WHERE id=%s", (self.bayad["zone"],))
        _, blocked = self.save(self.bayad, BAYAD_LOCALITY, address="New road")
        self.assertEqual((blocked.status_code, blocked.json()["error"]), (409, "unserved_locality"))
        self.assertEqual(self.a.send("POST", "/v1/address-quotes", {
            "cartId": cart["cartId"], "cartVersion": 2, "addressId": addr_id,
            "addressVersion": 1, "delivery": "immediate", "locality": BAYAD_LOCALITY,
        }).json()["error"], "refresh_slot")
        order_denied = self.a.send("POST", "/v1/orders", {
            "quoteId": quote["quoteId"], "cartVersion": 2, "method": "cod",
        }, HTTP_IDEMPOTENCY_KEY=str(uuid4()))
        self.assertEqual((order_denied.status_code, order_denied.json()["error"]), (409, "refresh_slot"))

    def test_cross_site_isolation_and_no_silent_reassignment(self):
        self.login("+12025550173")
        # Save address on Bayad; cannot quote/order against Ode catalogue
        bayad_addr, ok = self.save(self.bayad, BAYAD_LOCALITY)
        self.assertEqual(ok.status_code, 200)
        ode_cart = checked(self.a.send("POST", "/v1/carts", {"siteId": str(self.ode["site"])}), 201)
        self.assertEqual(self.a.send("POST", f"/v1/carts/{ode_cart['cartId']}/items", {
            "offerId": str(self.bayad["offer"]), "quantity": 1, "cartVersion": 1,
        }).status_code, 404)
        ode_cart = checked(self.a.send("POST", f"/v1/carts/{ode_cart['cartId']}/items", {
            "offerId": str(self.ode["offer"]), "quantity": 1, "cartVersion": 1,
        }), 200)
        mismatch = self.a.send("POST", "/v1/address-quotes", {
            "cartId": ode_cart["cartId"], "cartVersion": 2, "addressId": bayad_addr,
            "addressVersion": 1, "delivery": "immediate", "locality": ODE_LOCALITY,
        })
        self.assertEqual((mismatch.status_code, mismatch.json()["error"]), (409, "refresh_address"))
        # Listing addresses returns siteId + locality intact (never reassigned)
        listed = checked(self.a.get("/v1/addresses"), 200)["addresses"]
        self.assertEqual([(x["siteId"], x["locality"]) for x in listed], [(str(self.bayad["site"]), BAYAD_LOCALITY)])

    def test_use_once_save_new_update_delete_and_immutable_order_snapshot(self):
        self.login("+12025550174")
        # 1. Create saved address
        orig_id, res1 = self.save(self.bayad, BAYAD_LOCALITY, address="1, Patel Faliyu")
        self.assertEqual(res1.status_code, 200)
        # 2. Place order with saved address
        cart = checked(self.a.send("POST", "/v1/carts", {"siteId": str(self.bayad["site"])}), 201)
        cart = checked(self.a.send("POST", f"/v1/carts/{cart['cartId']}/items", {
            "offerId": str(self.bayad["offer"]), "quantity": 1, "cartVersion": 1,
        }), 200)
        quote = checked(self.a.send("POST", "/v1/address-quotes", {
            "cartId": cart["cartId"], "cartVersion": 2, "addressId": orig_id,
            "addressVersion": 1, "delivery": "immediate", "locality": BAYAD_LOCALITY,
        }), 201)
        order = checked(self.a.send("POST", "/v1/orders", {
            "quoteId": quote["quoteId"], "cartVersion": 2, "method": "cod",
        }, HTTP_IDEMPOTENCY_KEY=str(uuid4())), 201)
        # 3. Use-once (saved=False, fresh ID) leaves saved book unchanged
        once_id, res_once = self.save(self.bayad, BAYAD_LOCALITY, address="99, Guest House", saved=False)
        self.assertEqual(res_once.status_code, 200)
        self.assertNotEqual(once_id, orig_id)
        book1 = checked(self.a.get("/v1/addresses"), 200)["addresses"]
        self.assertEqual([x["address"] for x in book1], ["1, Patel Faliyu"])
        # 4. Save-as-new (saved=True, fresh ID) preserves original + adds second
        new_id, res_new = self.save(self.bayad, BAYAD_LOCALITY, address="2, Station Road", saved=True)
        self.assertEqual(res_new.status_code, 200)
        self.assertEqual(len(checked(self.a.get("/v1/addresses"), 200)["addresses"]), 2)
        # 5. Explicit update bumps version on original only
        _, res_upd = self.save(self.bayad, BAYAD_LOCALITY, address="1A, Updated Lane",
                               addr_id=orig_id, expected=1, saved=True)
        self.assertEqual((res_upd.status_code, res_upd.json()["version"]), (200, 2))
        # 6. Delete updated saved address
        self.assertEqual(self.a.send("DELETE", f"/v1/addresses/{orig_id}", {"expectedVersion": 2}).status_code, 200)
        # 7. Historical order snapshot remains byte-for-byte original!
        snap = checked(self.a.get(f"/v1/orders/{order['orderId']}/destination"), 200)
        self.assertEqual((snap["locality"], snap["address"]), (BAYAD_LOCALITY, "1, Patel Faliyu"))
        # 8. Session expiration during address edit (valid CSRF token) -> 401
        self.a.now += timedelta(seconds=settings.LOGIN_SESSION_SECONDS)
        _, expired = self.save(self.bayad, BAYAD_LOCALITY, address="After expiry")
        self.assertEqual(expired.status_code, 401)
        # Logout rotates CSRF; stale token gets 403, refreshed CSRF after logout gets 401
        self.a.now = NOW
        checked(self.a.send("POST", "/v1/auth/logout", {}), 200)
        _, stale_csrf = self.save(self.bayad, BAYAD_LOCALITY, address="After logout")
        self.assertEqual(stale_csrf.status_code, 403)
        self.a.csrf = self.a.get("/v1/auth/csrf").json()["csrfToken"]
        _, after_logout = self.save(self.bayad, BAYAD_LOCALITY, address="After logout")
        self.assertEqual(after_logout.status_code, 401)

    def test_n1b05_variants_distinct_across_quote_order_vendor_and_pickup(self):
        from .packing_fixture import post, staff
        self.login("+12025550175")
        # Create partner shop on Bayad with identical-price Neem & Mint 100 g soaps + blank-variant Salt
        with fixture_db() as db:
            shop = insert(db, "seller", label="Variant Shop", own_stock=False)
            db.execute("INSERT INTO partner_site(site_id,seller_id,active,prep_minutes,response_minutes) VALUES (%s,%s,true,10,5)",
                       (self.bayad["site"], shop))
            soap_prod = insert(db, "product", label="Bath Soap")
            salt_prod = insert(db, "product", label="Plain Salt")
            neem_sku = insert(db, "sku", product_id=soap_prod, pack="100 g", variant="Neem", requires_expiry=False)
            mint_sku = insert(db, "sku", product_id=soap_prod, pack="100 g", variant="Mint", requires_expiry=False)
            salt_sku = insert(db, "sku", product_id=salt_prod, pack="1 kg", variant="", requires_expiry=False)
            neem_off = insert(db, "offer", sku_id=neem_sku, seller_id=shop, unit_paise=3500, eligible=True)
            mint_off = insert(db, "offer", sku_id=mint_sku, seller_id=shop, unit_paise=3500, eligible=True)
            salt_off = insert(db, "offer", sku_id=salt_sku, seller_id=shop, unit_paise=2000, eligible=True)
            for off in (neem_off, mint_off, salt_off):
                db.execute("INSERT INTO partner_verified_stock(offer_id,units) VALUES (%s,10)", (off,))
            vendor_id = insert(db, "principal", enabled=True)
            insert(db, "vendor_grant", principal_id=vendor_id, seller_id=shop)
        from django.test import Client
        from .urls import SyntheticStaff
        vendor_c = Client(**{"ode.staff_actor": SyntheticStaff(vendor_id), "ode.clock": lambda: NOW})
        site_obj = type("S", (), {"zone": self.bayad["zone"], "site": self.bayad["site"]})()
        _, mgr = staff(site_obj, "manager")
        rider_id, rider = staff(site_obj, "rider")
        with override_settings(ROOT_URLCONF="m1.urls", MIDDLEWARE=[], ODE_BROWSER_DEMO=False, M2_ALLOW_SYNTHETIC_STAFF=True):
            for off in (neem_off, mint_off, salt_off):
                checked(vendor_c.put(f"/v1/vendor/offers/{off}/availability",
                                     {"expectedVersion": 0, "indicativeQuantity": 10},
                                     content_type="application/json", HTTP_IDEMPOTENCY_KEY=str(uuid4())), 200)
            # Vendor products list distinguishes Neem, Mint and leaves blank-variant Salt clean
            v_names = {o["offerId"]: o["name"] for o in checked(vendor_c.get("/v1/vendor/offers"), 200)["offers"]}
            self.assertEqual(v_names[str(neem_off)], "Bath Soap (Neem)")
            self.assertEqual(v_names[str(mint_off)], "Bath Soap (Mint)")
            self.assertEqual(v_names[str(salt_off)], "Plain Salt")

        # Customer quote & order snapshot preserve exact distinguishing names even after product rename
        addr_id, ok = self.save(self.bayad, BAYAD_LOCALITY, address="5, Variant Road")
        self.assertEqual(ok.status_code, 200)
        cart = checked(self.a.send("POST", "/v1/carts", {"siteId": str(self.bayad["site"])}), 201)
        cart = checked(self.a.send("POST", f"/v1/carts/{cart['cartId']}/items",
                                   {"offerId": str(neem_off), "quantity": 1, "cartVersion": cart["cartVersion"]}), 200)
        cart = checked(self.a.send("POST", f"/v1/carts/{cart['cartId']}/items",
                                   {"offerId": str(mint_off), "quantity": 1, "cartVersion": cart["cartVersion"]}), 200)
        cart = checked(self.a.send("POST", f"/v1/carts/{cart['cartId']}/items",
                                   {"offerId": str(salt_off), "quantity": 1, "cartVersion": cart["cartVersion"]}), 200)
        quote = checked(self.a.send("POST", "/v1/address-quotes", {
            "cartId": cart["cartId"], "cartVersion": cart["cartVersion"],
            "addressId": addr_id, "addressVersion": 1, "delivery": "immediate", "locality": BAYAD_LOCALITY,
        }), 201)
        q_names = {i["offerId"]: i["name"] for i in quote["items"]}
        self.assertEqual(q_names[str(neem_off)], "Bath Soap (Neem)")
        self.assertEqual(q_names[str(mint_off)], "Bath Soap (Mint)")
        self.assertEqual(q_names[str(salt_off)], "Plain Salt")
        order = checked(self.a.send("POST", "/v1/orders", {
            "quoteId": quote["quoteId"], "cartVersion": cart["cartVersion"], "method": "cod",
        }, HTTP_IDEMPOTENCY_KEY=str(uuid4())), 201)
        oid = order["orderId"]
        # Mutate product label & variant afterward: stored order_line & pickup MUST stay immutable!
        with fixture_db() as db:
            db.execute("UPDATE product SET label='Renamed Soap' WHERE id=%s", (soap_prod,))
            db.execute("UPDATE sku SET variant='Altered' WHERE id=%s", (neem_sku,))
        with override_settings(ROOT_URLCONF="m1.urls", MIDDLEWARE=[], ODE_BROWSER_DEMO=False, M2_ALLOW_SYNTHETIC_STAFF=True):
            req_items = checked(vendor_c.get("/v1/vendor/requests"), 200)["requests"][0]["items"]
            self.assertEqual({i["offerId"]: i["name"] for i in req_items},
                             {str(neem_off): "Bath Soap (Neem)", str(mint_off): "Bath Soap (Mint)", str(salt_off): "Plain Salt"})
            checked(post(vendor_c, f"/v1/vendor/requests/{oid}/accept", {"expectedVersion": 1, "prepMinutes": 5}, "va"), 200)
            manifest = [{"offerId": str(o), "quantity": 1} for o in (neem_off, mint_off, salt_off)]
            checked(post(vendor_c, f"/v1/vendor/requests/{oid}/ready",
                         {"expectedVersion": 2, "items": manifest, "packedAndChecked": True}, "vr"), 200)
            checked(post(mgr, f"/v1/staff/delivery/orders/{oid}/assign",
                         {"expectedVersion": 3, "riderId": str(rider_id)}, "vm"), 200)
            pickup = checked(rider.get(f"/v1/staff/delivery/tasks/{oid}"), 200)["items"]
            self.assertEqual({i["offerId"]: i["name"] for i in pickup},
                             {str(neem_off): "Bath Soap (Neem)", str(mint_off): "Bath Soap (Mint)", str(salt_off): "Plain Salt"})
