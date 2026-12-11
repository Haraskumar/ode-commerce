"""One-way upgrade rehearsal on the runner's newly created, empty database only."""
from django.core.management import call_command

from .packing_fixture import PackingOrder, checked, fixture_db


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
    call_command("migrate",interactive=False)
    call_command("migrate",interactive=False)
    if before != snapshot():
        raise AssertionError("Upgrade changed M2 facts")
    with fixture_db() as db:
        for table in ("delivery_task","delivery_event","cod_collection","cash_ack"):
            if db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]:
                raise AssertionError("Upgrade fabricated M3 records")
    print("Received, packed and cancelled M2 facts preserved; no M3 events or money invented.")


if __name__=="__main__":
    main()
