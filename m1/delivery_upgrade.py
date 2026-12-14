"""One-way upgrade rehearsal on the runner's newly created, empty database only."""
from unittest.mock import patch

from django.core.management import call_command

from . import delivery
from .fixture import NOW
from .partner_fixture import PartnerJourney

from .delivery_fixture import DeliveryOrder
from .vendor_fixture import Shop
from .packing_fixture import PackingOrder, checked, fixture_db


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
    call_command("migrate", interactive=False)
    call_command("migrate", interactive=False)
    if snapshot() != before or checked(delivered.manager.get(delivered.orders + "/cash"), 200) != cash_before:
        raise AssertionError("Upgrade changed orders or COD ledger")
    with fixture_db() as db:
        for table in ("shop_ready","shop_release"):
            if db.execute(f"SELECT EXISTS (SELECT FROM {table})").fetchone()[0]:
                raise AssertionError("Upgrade invented shop packing or pickup")
        if db.execute("SELECT outcome,version,hold_detail FROM partner_decision WHERE order_id=%s",
                      (order,)).fetchone() != ("accepted",2,None):
            raise AssertionError("Earlier partner acceptance was changed")
        parent = db.execute("SELECT godown_order_id::text,shop_order_id FROM delivery_task WHERE order_id=%s",
                            (delivered.id,)).fetchone()
        if parent != (delivered.id,None):
            raise AssertionError("Existing task lost its godown packing parent")
    offer, = checked(shop.client.get("/v1/vendor/offers"), 200)["offers"]
    if (offer["indicativeQuantity"], offer["version"]) != (3, 1):
        raise AssertionError("Upgrade changed a shop's actual report")
    print("Populated 0013 to 0016 plus replay preserved accepted unit, packing parent and COD ledger; no fabricated shop custody.")


if __name__=="__main__":
    main()
