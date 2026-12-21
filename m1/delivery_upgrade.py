"""One-way upgrade rehearsal on the runner's newly created, empty database only."""
import os
import hashlib
import json
import secrets
from unittest.mock import patch
from uuid import uuid4

from django.core.management import call_command
from django.contrib.auth.hashers import make_password
from django.test import override_settings
from Cryptodome.Cipher import AES

from . import delivery
from .fixture import NOW
from .partner_fixture import PartnerJourney

from .delivery_fixture import DeliveryOrder
from .vendor_fixture import Shop
from .packing_fixture import PackingOrder, checked, fixture_db, post


# Only the historical 0010 fixture uses this pre-direct SQL projection.
M3_VIEW = """
    SELECT p.id,p.state,p.fulfilment_version,q.site_id,q.zone_id,q.locality,
           d.rider_id,d.holder_id,d.phase,d.delivered_at,t.expected_paise
    FROM purchase p JOIN quote q ON q.id=p.quote_id JOIN packing k ON k.order_id=p.id
    JOIN tender t ON t.order_id=p.id JOIN site site ON site.id=q.site_id
    JOIN seller seller ON seller.id=site.seller_id AND seller.own_stock
    LEFT JOIN delivery_task d ON d.order_id=p.id
    WHERE k.phase='complete' AND t.method='cod' AND p.state IN ('packed','dispatched','delivered')
      AND NOT EXISTS (SELECT 1 FROM seller_group g WHERE g.order_id=p.id AND g.seller_id<>seller.id)
"""


def snapshot():
    with fixture_db() as db:
        return [db.execute(sql).fetchall() for sql in (
            "SELECT id,state,fulfilment_version,effective_revision_id FROM purchase ORDER BY id",
            "SELECT order_id,state,expected_paise FROM tender ORDER BY order_id",
            "SELECT order_id,seq,total_paise FROM revision ORDER BY order_id,seq",
            "SELECT id,cleared,held FROM lot ORDER BY id",
            "SELECT id,qty,disposition FROM reservation ORDER BY id",
            "SELECT id,booked FROM slot ORDER BY id",
            "SELECT order_id,version,operation FROM packing_event ORDER BY order_id,version",
            "SELECT reservation_id,issued_qty FROM stock_issue ORDER BY reservation_id",
        )]


def main():
    with fixture_db() as db:
        if db.execute("SELECT to_regclass('public.django_migrations')").fetchone()[0] is not None:
            raise RuntimeError("Refusing to change an existing database")
    # Historical fixtures predate the intake view. Limit the legacy admission
    # behaviour to this fresh, fenced upgrade process, before installing 0029.
    legacy_intake = patch("m1.intake.require_open", return_value=None)
    legacy_shortage = patch("m1.partner.shortage", return_value=None)
    legacy_shortage.start()
    legacy_intake.start()
    call_command("migrate","m1","0008",interactive=False)
    packed = PackingOrder("+12025550166")
    checked(packed.assign(),200)
    item = checked(packed.packer.get(packed.task_path),200)["items"][0]
    checked(packed.pick(packed.packer,2,item["reservationId"]),200)
    checked(packed.complete(packed.packer,3),200)
    cancelled = PackingOrder("+12025550167")
    checked(cancelled.cancel(1),200)
    PackingOrder("+12025550168")
    before = snapshot()
    call_command("migrate","m1","0010",interactive=False)
    if before != snapshot():
        raise AssertionError("Upgrade changed M2 facts")
    with fixture_db() as db:
        for table in ("delivery_task","delivery_event","cod_collection","cash_ack"):
            if db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]:
                raise AssertionError("Upgrade fabricated M3 records")
    print("Received, packed and cancelled M2 facts preserved; no M3 events or money invented.")

    with patch.object(delivery,"VIEW",M3_VIEW):
        delivered = DeliveryOrder("+12025550169")
        checked(delivered.assign(), 200)
        checked(delivered.pickup(), 200)
        checked(delivered.cash(), 200)
        checked(delivered.deliver(delivered.proof()), 200)
        checked(delivered.handover(), 200)
        before = snapshot()
        cash_before = checked(delivered.manager.get(delivered.orders + "/cash"), 200)
    call_command("migrate","m1","0011",interactive=False)
    with fixture_db() as db:
        if db.execute("SELECT EXISTS (SELECT FROM vendor_grant) OR EXISTS "
                      "(SELECT FROM vendor_availability_event)").fetchone()[0]:
            raise AssertionError("Upgrade fabricated partner authority or availability")
    shop = Shop()
    checked(shop.report(0, 3), 200)
    call_command("migrate","m1","0013",interactive=False)
    with fixture_db() as db:
        for table in ("partner_site","partner_request","partner_decision","partner_verified_stock"):
            if db.execute(f"SELECT EXISTS (SELECT FROM {table})").fetchone()[0]:
                raise AssertionError("Migration invented partner operational state")
    if snapshot() != before:
        raise AssertionError("Earlier upgrade changed order facts")
    j = PartnerJourney()
    checked(j.shop.report(0,1),200)
    _, receipt = j.order(j.buyer)
    order = receipt["orderId"]
    # Populate 0013 using its actual columns and acceptance trigger, before 0014 adds diagnostics.
    with fixture_db() as db:
        db.execute("""INSERT INTO partner_decision(order_id,actor_id,command_key,digest,happened_at,
            outcome,ready_at,delivery_eta,version) VALUES (%s,%s,'upgrade','fixture',%s,'accepted',%s,%s,2)""",
            (order,j.shop.actor,NOW,NOW,NOW))
        db.execute("UPDATE purchase SET state='confirmed',fulfilment_version=2 WHERE id=%s",(order,))
    before = snapshot()
    call_command("migrate","m1","0016",interactive=False)
    if snapshot()!=before:
        raise AssertionError("Earlier migration changed order history")
    from .direct_fixture import journey
    with fixture_db() as db:
        if db.execute("SELECT EXISTS(SELECT FROM shop_ready) OR EXISTS(SELECT FROM shop_release)").fetchone()[0]:
            raise AssertionError("Earlier migration invented shop custody")
    journey(addressed=False)
    # 0016 admitted individual lines from both sources; later readers must not
    # mistake a preserved mixed cart for a single eligible partner.
    historical = PartnerJourney()
    checked(historical.shop.report(0,2),200)
    buyer = historical.buyer
    mixed = checked(historical.add(buyer,historical.cart(buyer)),200)
    with fixture_db() as db:
        db.execute("INSERT INTO cart_item(cart_id,offer_id,qty) VALUES (%s,%s,1)",
                   (mixed["cartId"],historical.site.offer))
        receipts = db.execute("SELECT ref,order_id,rider_id,amount_paise FROM cod_collection ORDER BY ref").fetchall()
        handovers = db.execute("SELECT ref,collection_ref,manager_id,actual_paise FROM cash_ack ORDER BY ref").fetchall()
        ready_before = db.execute("SELECT order_id,offer_id FROM shop_ready ORDER BY order_id").fetchall()
        release_before = db.execute("SELECT order_id,assignment_version FROM shop_release ORDER BY order_id").fetchall()
    before = snapshot()
    call_command("migrate","m1","0018",interactive=False)
    if snapshot()!=before:
        raise AssertionError("Address migration changed earlier order facts")
    # Populate a real legacy DPAPI record on its original Windows identity. Do not rewrite it.
    from .addresses import protect
    legacy_id = uuid4()
    legacy = protect(b'{"address":"Historical fixture"}')
    with fixture_db() as db:
        db.execute("INSERT INTO customer_destination VALUES (%s,%s,%s,'synthetic-ode',1,true,%s)",
                   (legacy_id,historical.site.customer,historical.site.site,legacy))
    def addressed_checkout(address_id, qty):
        cart = checked(historical.add(buyer,historical.cart(buyer),qty=qty),200)
        quote = checked(post(buyer,"/v1/address-quotes",{"cartId":cart["cartId"],"cartVersion":cart["cartVersion"],
            "delivery":"immediate","locality":"synthetic-ode","addressId":str(address_id),"addressVersion":1}),201)
        receipt = checked(historical.submit(buyer,quote,str(address_id)),201)
        return quote["quoteId"], receipt["orderId"]

    legacy_quote, legacy_order = addressed_checkout(legacy_id,1)
    before = snapshot()
    call_command("migrate","m1","0020",interactive=False)
    with fixture_db() as db:
        # Reproduce the old runner's explicit grants, absent on a fresh migration-only database.
        db.execute("""GRANT EXECUTE ON FUNCTION m5_owner_stop(uuid,uuid),m5_rider_destination(uuid,uuid),
            m6_owner_stop(uuid,uuid),m6_rider_destination(uuid,uuid) TO ode_checkout""")
    call_command("migrate","m1","0021",interactive=False)
    def identities():
        with fixture_db() as db:
            return [db.execute(f"SELECT * FROM {table} ORDER BY id").fetchall()
                    for table in ("principal","customer","staff_grant","vendor_grant")]
    existing = identities()
    call_command("migrate","m1","0022",interactive=False)
    if identities()!=existing:
        raise AssertionError("Workforce migration changed existing principals, customers or grants")
    with fixture_db() as db:
        if db.execute("""SELECT EXISTS(SELECT FROM workforce_account)
                OR EXISTS(SELECT FROM workforce_session) OR EXISTS(SELECT FROM workforce_admin_event)""").fetchone()[0]:
            raise AssertionError("Workforce migration created credentials or authority")
        from . import workforce_factor
        key,nonce = secrets.token_bytes(32),secrets.token_bytes(12)
        hashes = [hashlib.sha256(secrets.token_bytes(24)).hexdigest() for _ in range(32)]
        aes = AES.new(key,AES.MODE_GCM,nonce=nonce)
        aes.update(workforce_factor.LEGACY+j.shop.actor.bytes)
        data,tag = aes.encrypt_and_digest(json.dumps(hashes).encode())
        blob = workforce_factor.LEGACY+nonce+tag+data
        db.execute("""INSERT INTO workforce_account(principal_id,login,password_hash,factor,last_step)
            VALUES (%s,'old-vendor',%s,%s,18)""",(j.shop.actor,make_password(secrets.token_urlsafe(32)),blob))
    call_command("migrate","m1","0027",interactive=False)
    legacy_intake.stop()
    legacy_shortage.stop()
    call_command("migrate",interactive=False)
    call_command("migrate",interactive=False)
    with fixture_db() as db, override_settings(WORKFORCE_FACTOR_KEY=key.hex()):
        saved,step = db.execute("SELECT factor,last_step FROM workforce_account WHERE principal_id=%s",
                                (j.shop.actor,)).fetchone()
        if (saved,step)!=(blob,18) or json.loads(workforce_factor.open_secret(j.shop.actor,saved))!=hashes:
            raise AssertionError("Legacy workforce factor changed or could not be authenticated")
    if identities()!=existing:
        raise AssertionError("Recovery migration changed principal or grant history")
    if snapshot() != before or checked(delivered.manager.get(delivered.orders + "/cash"), 200) != cash_before:
        raise AssertionError("Upgrade changed orders or COD ledger")
    with fixture_db() as db:
        if (receipts!=db.execute("SELECT ref,order_id,rider_id,amount_paise FROM cod_collection ORDER BY ref").fetchall()
            or handovers!=db.execute("SELECT ref,collection_ref,manager_id,actual_paise FROM cash_ack ORDER BY ref").fetchall()
            or ready_before!=db.execute("SELECT order_id,offer_id FROM shop_ready ORDER BY order_id").fetchall()
            or release_before!=db.execute("SELECT order_id,assignment_version FROM shop_release ORDER BY order_id").fetchall()):
            raise AssertionError("0016 upgrade changed custody or COD receipts")
        frozen = db.execute("SELECT quote_id::text,address_id,version,sealed FROM quote_destination").fetchall()
        if frozen!=[(legacy_quote,legacy_id,1,legacy)] or db.execute(
                "SELECT id,sealed FROM customer_destination").fetchall()!=[(legacy_id,legacy)]:
            raise AssertionError("Upgrade changed historical address or quote snapshot")
        for projection in ("m5_owner_stop","m5_rider_destination","m6_owner_stop","m6_rider_destination"):
            allowed = db.execute("SELECT has_function_privilege('ode_checkout',%s,'execute')",
                                 (projection+"(uuid,uuid)",)).fetchone()[0]
            if allowed != projection.startswith("m6_"):
                raise AssertionError("Incorrect stop projection grants after 0020 upgrade")
        if db.execute("SELECT outcome,version,hold_detail FROM partner_decision WHERE order_id=%s",
                      (order,)).fetchone() != ("accepted",2,None):
            raise AssertionError("Earlier partner acceptance was changed")
        parent = db.execute("SELECT godown_order_id::text,shop_order_id FROM delivery_task WHERE order_id=%s",
                            (delivered.id,)).fetchone()
        if parent != (delivered.id,None):
            raise AssertionError("Existing task lost its godown packing parent")
    stop = "/v1/orders/"+legacy_order+"/destination"
    if checked(buyer.get(stop),503)!={"error":"destination_protection_unavailable"}:
        raise AssertionError("Legacy destination did not fail closed")
    with patch.dict(os.environ,ODE_ADDRESS_LEGACY_DPAPI="original-user"):
        if checked(buyer.get(stop),200)["address"]!="Historical fixture":
            raise AssertionError("Original-host legacy compatibility failed")
    current = checked(buyer.get("/v1/carts/"+mixed["cartId"]),200)
    if not current["estimate"]["requiresConsolidation"] or checked(historical.quote(buyer,current),409)!={
            "error":"godown_consolidation_required"}:
        raise AssertionError("Historical mixed cart incorrectly eligible for direct delivery")
    with fixture_db() as db:
        db.execute("UPDATE partner_verified_stock SET units=2 WHERE offer_id=%s",(historical.shop.offer,))
    address = uuid4()
    checked(buyer.put("/v1/addresses/"+str(address),{"expectedVersion":0,"saved":False,
        "siteId":str(historical.site.site),"locality":"synthetic-ode","address":"New fixture",
        "landmark":"","contact":"Knock"},content_type="application/json"),200)
    _, new_order = addressed_checkout(address,2)
    if checked(buyer.get("/v1/orders/"+new_order+"/destination"),200)["address"]!="New fixture":
        raise AssertionError("New destination did not round trip")
    checked(historical.reply(new_order),200)
    checked(post(historical.shop.client,"/v1/vendor/requests/"+new_order+"/ready",{"expectedVersion":2,
        "packedAndChecked":True,"items":[{"offerId":str(historical.shop.offer),"quantity":2}]}),200)
    offer, = checked(shop.client.get("/v1/vendor/offers"), 200)["offers"]
    if (offer["indicativeQuantity"], offer["version"]) != (3, 1):
        raise AssertionError("Upgrade changed a shop's actual report")
    from .rehearsal import migrations
    with fixture_db() as db:
        applied = db.execute("SELECT name FROM django_migrations WHERE app='m1' ORDER BY name").fetchall()
        if [name for name, in applied] != migrations():
            raise AssertionError("Incomplete upgrade")
    print(f"Populated upgrade through {applied[-1][0]}: preserved workforce factor, identities, grants, orders, custody, cash and legacy snapshots; "
          "grants, mixed cart, new encrypted checkout, multi-unit packing and replay passed.")


if __name__=="__main__":
    main()
