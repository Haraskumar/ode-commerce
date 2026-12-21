import hashlib
import importlib.metadata
from copy import copy
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from threading import Barrier
import unittest
from unittest.mock import patch

from .fixture import Basket, NOW, fixture_db, insert

from django.db import IntegrityError, connection, connections, transaction
from django.test import Client, override_settings

from . import checkout
from .urls import SyntheticActor


def update(sql, *params):
    with fixture_db() as db:
        db.execute(sql, params)


def race(*calls):
    """Synchronize independent, real PostgreSQL sessions before the HTTP commands."""
    gate = Barrier(len(calls), timeout=15)

    def run(call):
        try:
            with connection.cursor() as cur:
                cur.execute("SELECT pg_backend_pid()")
                pid = cur.fetchone()[0]
            gate.wait()
            return pid, call()
        finally:
            connections.close_all()

    with ThreadPoolExecutor(max_workers=len(calls)) as pool:
        results = list(pool.map(run, calls))
    if len({pid for pid, _ in results}) != len(calls):
        raise AssertionError("Race did not use distinct PostgreSQL sessions")
    return [response for _, response in results]


class CheckoutTests(unittest.TestCase):
    def setUp(self):
        self.b = Basket()

    def assert_state(self, count, b=None):
        b = b or self.b
        # Compare per-line holds, not just aggregate basket units. Filter by this
        # fixture's slot so another synthetic customer in a race is counted too.
        with fixture_db() as db:
            def scalar(sql):
                return db.execute(sql, (b.slot,)).fetchone()[0]

            self.assertEqual(scalar("SELECT booked FROM slot WHERE id=%s"), count)
            self.assertEqual(scalar("SELECT count(*) FROM purchase WHERE slot_id=%s"), count)
            for table in ("revision", "seller_group", "tender", "command_result"):
                self.assertEqual(scalar(f"SELECT count(*) FROM {table} x JOIN purchase p ON p.id=x.order_id WHERE p.slot_id=%s"), count)
            self.assertEqual(scalar("""SELECT count(*) FROM charge x JOIN purchase p ON p.id=x.order_id
                                      WHERE p.slot_id=%s AND x.kind='fee'"""), count)
            self.assertEqual(scalar("""SELECT count(*) FROM cart c WHERE c.consumed AND EXISTS
                                      (SELECT 1 FROM quote q WHERE q.cart_id=c.id AND q.slot_id=%s)"""), count)
            lines = db.execute("""SELECT c.qty,(SELECT sum(r.qty) FROM reservation r WHERE r.line_id=c.line_id)
                                  FROM charge c JOIN purchase p ON p.id=c.order_id
                                  WHERE p.slot_id=%s AND c.kind='goods'""", (b.slot,)).fetchall()
            self.assertEqual(len(lines), count)  # these fixture orders have one line
            for qty, held in lines:
                self.assertEqual((qty, held), (b.qty, b.qty))
            self.assertEqual(db.execute("SELECT sum(held) FROM lot WHERE site_id=%s", (b.site,)).fetchone()[0],
                             count * b.qty)
            self.assertEqual(scalar("""SELECT count(*) FROM allocation a JOIN purchase p ON p.id=a.order_id
                WHERE p.slot_id=%s"""), count * 2)
            self.assertEqual(scalar("""SELECT count(*) FROM tender t JOIN purchase p ON p.id=t.order_id
                WHERE p.slot_id=%s AND t.method='cod' AND t.state='due'"""), count)
            self.assertIsNone(db.execute("SELECT to_regclass('public.receipt')").fetchone()[0])

    def test_mv01_build(self):
        lock = Path(__file__).resolve().parents[1] / "requirements-m1.lock"
        for entry in lock.read_text().splitlines():
            pin, digest = entry.split(" --hash=sha256:")
            name, version = pin.split("==")
            self.assertEqual(importlib.metadata.version(name), version)
            self.assertEqual(len(bytes.fromhex(digest)), hashlib.sha256().digest_size)
        with connection.cursor() as cur:
            cur.execute("""SELECT current_database(),current_user,inet_server_addr()::text,
                           current_setting('server_version_num')::int / 10000,
                           has_table_privilege(current_user,'revision','UPDATE')""")
            self.assertEqual(cur.fetchone(), ("ode_m1_test", "ode_checkout", "127.0.0.1/32", 17, False))
        response = self.b.post(customerId="SYNTHETIC_PRIVATE_SENTINEL")
        self.assertNotIn(b"SYNTHETIC_PRIVATE_SENTINEL", response.content)
        self.assert_state(0)

    def test_mv02_boundary_and_revocation(self):
        b = self.b
        for field in ("customerId", "fee", "state"):
            self.assertEqual(b.post(**{field: "PRIVATE_SENTINEL"}).json(), {"error": "invalid_request"})
        for body in ('{"quoteId":"a","quoteId":"b"}', '{"x":"' + "x"*4500 + '"}', "not-json"):
            response = Client().post("/v1/orders", body, content_type="application/json",
                                     HTTP_IDEMPOTENCY_KEY="bad", **{"ode.synthetic_actor": SyntheticActor(b.actor)})
            self.assertEqual(response.status_code, 400)
        anonymous = Client().post("/v1/orders", HTTP_ODE_SYNTHETIC_ACTOR=str(b.actor))
        self.assertEqual(anonymous.status_code, 401)
        self.assert_state(0)
        created = b.post()
        self.assertEqual(created.status_code, 201)
        foreign = b.post(actor=Basket().actor)
        self.assertEqual((foreign.status_code, foreign.json()), (404, {"error": "not_found"}))
        update("UPDATE customer SET suspended=true WHERE id=%s", b.customer)
        self.assertEqual(b.post().json(), created.json())
        _, q = b.new_cart()
        self.assertEqual(b.post(key="new", quote=q).status_code, 403)
        update("UPDATE principal SET enabled=false WHERE id=%s", b.actor)
        self.assertEqual(b.post().status_code, 401)
        self.assert_state(1)

    def test_mv03_current_terms(self):
        self.assertEqual([checkout.immediate_fee(n) for n in (9899,9900,9999,10000,19999,20000,24999,25000)],
                         [2000,1000,1000,1000,1000,500,500,0])
        for sql, value, attr, status in [
            ("UPDATE offer SET unit_paise=%s WHERE id=%s", 11999, "offer", 409),
            ("UPDATE offer SET eligible=%s WHERE id=%s", False, "offer", 409),
            ("UPDATE offer SET listed=%s WHERE id=%s", False, "offer", 409),
            ("UPDATE cart SET version=%s WHERE id=%s", 3, "cart", 409),
            ("UPDATE customer SET prepaid_only=%s WHERE id=%s", True, "customer", 403),
            ("UPDATE quote SET expires_at=%s WHERE id=%s", NOW, "quote", 409),
        ]:
            with self.subTest(sql=sql):
                b = Basket()
                update(sql, value, getattr(b, attr))
                self.assertEqual(b.post().status_code, status)
                self.assert_state(0, b)
        self.assertEqual(self.b.post().json()["payablePaise"], 13000)
        self.assert_state(1)

    def test_mv04_feasibility(self):
        for sql, params, attr in [
            ("UPDATE zone SET active=false WHERE id=%s", (), "zone"),
            ("UPDATE slot SET closed=true WHERE id=%s", (), "slot"),
            ("UPDATE slot SET capacity=0 WHERE id=%s", (), "slot"),
            ("UPDATE slot SET starts_at=%s, ends_at=%s WHERE id=%s", (NOW-timedelta(hours=2), NOW-timedelta(hours=1)), "slot"),
            ("UPDATE slot SET ends_at=%s WHERE id=%s", (NOW.replace(hour=22, minute=1),), "slot"),
        ]:
            b = Basket()
            update(sql, *params, getattr(b, attr))
            self.assertEqual(b.post().status_code, 409)
            self.assert_state(0, b)
        b = self.b
        tomorrow = NOW + timedelta(days=1)
        update("UPDATE slot SET starts_at=%s, ends_at=%s WHERE id=%s", tomorrow, tomorrow+timedelta(hours=1), b.slot)
        b.quote = b.new_quote(b.cart, b.customer, eta=tomorrow+timedelta(minutes=20))
        self.assertEqual(b.post().json(), {"error": "refresh_stock"})
        self.assert_state(0)
        update("UPDATE lot SET expiry=%s WHERE id=%s", tomorrow.date(), b.lot)
        self.assertEqual(b.post().status_code, 201)
        self.assert_state(1)

    def test_mv05_replay(self):
        b = self.b
        responses = race(b.post, b.post)
        self.assertEqual(sorted(r.status_code for r in responses), [200,201])
        self.assertEqual(responses[0].json(), responses[1].json())
        # Client has lost the success response; only the original request is available.
        retry = b.post()
        self.assertEqual((retry.status_code, retry.json()), (200, responses[0].json()))
        self.assertEqual(b.post(cartVersion=3).json(), {"error":"key_conflict"})
        _, q = b.new_cart()
        self.assertEqual(b.post(quote=q).json(), {"error":"key_conflict"})
        self.assert_state(1)

    def test_mv06_two_quotes_one_cart(self):
        b = self.b
        q = b.new_quote(b.cart,b.customer)
        results = race(b.post, lambda: b.post(key="second", quote=q))
        self.assertEqual(sorted(r.status_code for r in results), [201,409])
        winner, conflict = sorted(results, key=lambda r: r.status_code)
        self.assertEqual(conflict.json(), {"error": "cart_consumed", "orderId": winner.json()["orderId"]})
        self.assert_state(1)

    def test_mv06_last_unit(self):
        b = self.b
        other = Basket()
        _, q = b.new_cart(other.customer)
        results = race(b.post, lambda: b.post(quote=q, actor=other.actor))
        self.assertEqual(sorted(r.status_code for r in results), [201,409])
        self.assertEqual(next(r for r in results if r.status_code == 409).json(), {"error": "refresh_stock"})
        self.assert_state(1)

    def test_mv07_split_and_rollback(self):
        b = Basket(qty=2, stock=1)
        with fixture_db() as db:
            insert(db,"lot",offer_id=b.offer,site_id=b.site,expiry=NOW.date(),cleared=1)
        original = checkout.plan_holds

        def incomplete(*args):
            plan = original(*args)
            plan[b.offer].pop()
            return plan

        with patch.object(checkout,"plan_holds",incomplete):
            self.assertEqual(b.post().status_code, 500)  # deferred SQL constraint at commit
        self.assert_state(0, b)
        self.assertEqual(b.post().status_code, 201)
        self.assert_state(1, b)

    def test_review_mv07_invalid_database_links(self):
        b = self.b
        other = Basket()
        self.assertEqual(b.post().status_code, 201)
        self.assertEqual(other.post().status_code, 201)
        with fixture_db() as db:
            def records(quote):
                return db.execute("""
                    SELECT p.id, p.effective_revision_id, g.id, l.id, c.id, t.id
                    FROM purchase p JOIN seller_group g ON g.order_id=p.id
                    JOIN order_line l ON l.group_id=g.id JOIN charge c ON c.line_id=l.id
                    JOIN tender t ON t.order_id=p.id WHERE p.quote_id=%s
                """, (quote,)).fetchone()
            order, revision, group, line, charge, _ = records(b.quote)
            _, foreign_rev, _, _, _, foreign_tender = records(other.quote)
        invalid = [
            ("""INSERT INTO order_line(group_id,order_id,offer_id,seller_id,product_label,pack_label)
                VALUES (%s,%s,%s,%s,'Fixture','1')""", (group,order,other.offer,b.seller)),
            ("INSERT INTO reservation(line_id,lot_id,offer_id,qty) VALUES (%s,%s,%s,1)",
             (line,other.lot,b.offer)),
            ("INSERT INTO allocation(charge_id,tender_id,order_id,amount_paise) VALUES (%s,%s,%s,1)",
             (charge,foreign_tender,order)),
            ("""INSERT INTO charge(order_id,revision_id,kind,qty,unit_paise,net_paise,eligible)
                VALUES (%s,%s,'fee',1,1000,1000,false)""", (order,revision)),
        ]
        for sql, params in invalid:
            with self.subTest(sql=sql), self.assertRaises(IntegrityError):
                with transaction.atomic(), connection.cursor() as cur:
                    cur.execute(sql, params)
        # A foreign fee revision would also collide with its one-fee index.
        # Use a valid goods line for that order, not a second fee, to isolate the FK.
        insert_charge = """INSERT INTO charge(order_id,revision_id,line_id,kind,qty,unit_paise,net_paise,eligible)
                           VALUES (%s,%s,%s,%s,1,1000,%s,false)"""
        for params, state, name in [
            ((order, revision, None, "fee", 999), "23514", None),
            ((order, foreign_rev, line, "goods", 1000), "23503", "charge_revision_id_order_id_fkey"),
            ((order, revision, None, "goods", 1000), "23514", None),
        ]:
            with self.subTest(params=params), self.assertRaises(IntegrityError) as raised:
                with transaction.atomic(), connection.cursor() as cur:
                    cur.execute(insert_charge, params)
            self.assertEqual(raised.exception.__cause__.sqlstate, state)
            if name:
                self.assertEqual(raised.exception.__cause__.diag.constraint_name, name)
        # Runtime cannot rewrite a committed purchase; separately prove the
        # deferred same-order reference rejects a cross-order pointer at commit.
        import psycopg
        with self.assertRaises(psycopg.IntegrityError), fixture_db() as db:
            db.execute("UPDATE purchase SET effective_revision_id=%s WHERE id=%s", (foreign_rev,order))
        self.assert_state(1,b)
        self.assert_state(1,other)

    def test_mv07_two_skus_in_opposite_cart_order(self):
        b = Basket(stock=2)
        other = Basket()
        with fixture_db() as db:
            sku = db.execute("SELECT sku_id FROM offer WHERE id=%s",(other.offer,)).fetchone()[0]
            second = insert(db,"offer",sku_id=sku,seller_id=b.seller,unit_paise=2000,eligible=False)
            insert(db,"lot",offer_id=second,site_id=b.site,expiry=NOW.date(),cleared=2)
            second_cart = insert(db,"cart",customer_id=other.customer,version=2)
            for cart,offer in [(b.cart,second),(second_cart,second),(second_cart,b.offer)]:
                db.execute("INSERT INTO cart_item VALUES (%s,%s,1)",(cart,offer))
        q1 = b.new_quote(b.cart,b.customer)
        q2 = b.new_quote(second_cart,other.customer)
        responses = race(lambda: b.post(quote=q1),lambda: b.post(quote=q2,actor=other.actor))
        self.assertEqual([r.status_code for r in responses],[201,201])
        for r in responses:
            self.assertEqual((r.json()["feePaise"],r.json()["payablePaise"]),(1000,15000))
        with fixture_db() as db:
            self.assertEqual(db.execute("SELECT booked FROM slot WHERE id=%s",(b.slot,)).fetchone()[0],2)
            self.assertEqual(db.execute("SELECT count(*),sum(held) FROM lot WHERE site_id=%s",
                                        (b.site,)).fetchone(),(2,4))
            counts = db.execute("""
                SELECT p.id,count(DISTINCT l.id),sum(r.qty) FROM purchase p
                JOIN order_line l ON l.order_id=p.id JOIN reservation r ON r.line_id=l.id
                WHERE p.slot_id=%s GROUP BY p.id
            """,(b.slot,)).fetchall()
            self.assertEqual([row[1:] for row in counts],[(2,2),(2,2)])


    def test_review_concurrent_independent_slots_share_read_only_masters(self):
        b = self.b
        independent = copy(b)
        with fixture_db() as db:
            independent.actor = insert(db, "principal", enabled=True)
            independent.customer = insert(db, "customer", principal_id=independent.actor)
            independent.slot = insert(db, "slot", zone_id=b.zone, starts_at=NOW,
                                      ends_at=NOW + timedelta(hours=1), capacity=1)
            product = db.execute("SELECT product_id FROM sku JOIN offer ON sku.id=offer.sku_id WHERE offer.id=%s",
                                 (b.offer,)).fetchone()[0]
            sku = insert(db, "sku", product_id=product, pack="second pack", requires_expiry=False)
            independent.offer = insert(db, "offer", sku_id=sku, seller_id=b.seller, unit_paise=12000, eligible=True)
            insert(db, "lot", site_id=b.site, offer_id=independent.offer, cleared=1)
        independent.cart, independent.quote = independent.new_cart()

        def submit_second():
            try:
                return independent.post()
            finally:
                connections.close_all()

        # Keep all locks of the first checkout until the second has committed.
        # Unlike a timing-only race, an exclusive shared-master lock cannot pass this test.
        with transaction.atomic():
            status, _ = checkout.submit(b.actor, "first", {"quoteId": str(b.quote), "cartVersion": 2,
                                                           "method": "cod"}, lambda: NOW)
            self.assertEqual(status, 201)
            with ThreadPoolExecutor(max_workers=1) as pool:
                self.assertEqual(pool.submit(submit_second).result(timeout=15).status_code, 201)
        with fixture_db() as db:
            self.assertEqual(db.execute("SELECT sum(booked) FROM slot WHERE zone_id=%s", (b.zone,)).fetchone()[0], 2)
            self.assertEqual(db.execute("SELECT sum(held) FROM lot WHERE site_id=%s", (b.site,)).fetchone()[0], 2)

    def test_review_finalized_bill_and_scope(self):
        import psycopg
        b = self.b
        other = Basket()
        order = b.post().json()["orderId"]
        with fixture_db() as db:
            line, group = db.execute("SELECT id,group_id FROM order_line WHERE order_id=%s", (order,)).fetchone()
            local_lot = insert(db, "lot", site_id=b.site, offer_id=b.offer, cleared=1)
            foreign_lot = insert(db, "lot", site_id=other.site, offer_id=b.offer, cleared=1)
            sku = insert(db, "sku", product_id=insert(db,"product",label="second"), pack="1", requires_expiry=False)
            extra_offer = insert(db, "offer", sku_id=sku, seller_id=b.seller, unit_paise=1000, eligible=True)
        hold_sql = "INSERT INTO reservation(line_id,offer_id,lot_id,qty) VALUES (%s,%s,%s,1)"
        for sql, params, name in [
            (hold_sql, (line,b.offer,local_lot), "initial_checkout_sealed"),
            (hold_sql, (line,b.offer,foreign_lot), "reservation_quote_site"),
            ("""INSERT INTO order_line(group_id,order_id,offer_id,seller_id,product_label,pack_label)
                VALUES (%s,%s,%s,%s,'second','1')""", (group,order,extra_offer,b.seller), "initial_checkout_sealed"),
        ]:
            with self.subTest(name=name), self.assertRaises(IntegrityError) as raised:
                with transaction.atomic(), connection.cursor() as cur:
                    cur.execute(sql, params)
            self.assertEqual(raised.exception.__cause__.diag.constraint_name, name)
        # Even the fixture writer cannot make the replay target or quote cross scope.
        for sql, params, name in [
            ("UPDATE command_result SET actor_id=%s WHERE order_id=%s",
             (other.actor,order), "command_result_customer_id_actor_id_fkey"),
            ("""INSERT INTO quote (customer_id,cart_id,cart_version,policy_id,slot_id,site_id,zone_id,
                                   terms,locality,expires_at,eta)
                SELECT customer_id,cart_id,cart_version,policy_id,slot_id,%s,zone_id,
                       terms,locality,expires_at,eta FROM quote WHERE id=%s""",
             (other.site,b.quote), "quote_site_id_zone_id_fkey"),
        ]:
            with self.subTest(name=name), self.assertRaises(psycopg.errors.ForeignKeyViolation) as raised:
                with fixture_db() as db:
                    db.execute(sql, params)
            self.assertEqual(raised.exception.diag.constraint_name, name)
        self.assert_state(1)

    def test_review_allocation_conservation(self):
        def underallocate(execute, sql, params, many, context):
            if "INSERT INTO allocation" in sql:
                sql = sql.replace("order_id,net_paise FROM charge", "order_id,net_paise-(kind='goods')::int FROM charge")
            return execute(sql, params, many, context)

        with connection.execute_wrapper(underallocate):
            self.assertEqual(self.b.post().status_code, 500)
        self.assert_state(0)
        self.assertEqual(self.b.post().status_code, 201)
        self.assert_state(1)

    def test_review_guard_and_column_privileges(self):
        with override_settings(M1_ALLOW_SYNTHETIC_ACTOR=False):
            self.assertEqual(self.b.post().status_code, 401)
        self.assert_state(0)
        with connection.cursor() as cur:
            for table, column in [(t, "id") for t in
                                  ("principal","customer","zone","site","policy","seller","sku","product","offer")] + [
                                      ("offer","unit_paise"), ("slot","capacity"), ("lot","cleared")]:
                cur.execute("SELECT has_column_privilege(current_user,%s,%s,'UPDATE')", (table,column))
                self.assertFalse(cur.fetchone()[0], (table,column))

    def test_review_excluded_threshold_and_second_sku_recovery(self):
        b = self.b
        update("UPDATE offer SET unit_paise=9800 WHERE id=%s", b.offer)
        with fixture_db() as db:
            product = insert(db, "product", label="excluded cone")
            sku = insert(db,"sku",product_id=product,pack="1 cone",requires_expiry=False)
            addon = insert(db,"offer",sku_id=sku,seller_id=b.seller,unit_paise=3000,eligible=False)
            db.execute("INSERT INTO cart_item VALUES (%s,%s,1)", (b.cart, addon))
        b.quote = b.new_quote(b.cart,b.customer)
        self.assertEqual(b.post().json(), {"error": "refresh_stock"})
        self.assert_state(0)
        with fixture_db() as db:
            insert(db,"lot",site_id=b.site,offer_id=addon,cleared=1)
        response = b.post()  # identical key, input and quote after replenishment
        self.assertEqual(response.status_code, 201)
        self.assertEqual((response.json()["feePaise"], response.json()["payablePaise"]), (2000,14800))
        self.assertTrue(response.json()["deliveryEstimate"].endswith("+05:30"))
        self.assertEqual(b.post().json(), response.json())

    def test_review_fefo_and_undated(self):
        b = Basket(qty=2, stock=0)
        with fixture_db() as db:
            undated = insert(db,"lot",site_id=b.site,offer_id=b.offer,cleared=2)
            second = insert(db,"lot",site_id=b.site,offer_id=b.offer,cleared=1,expiry=NOW.date()+timedelta(days=1))
        self.assertEqual(b.post().json(), {"error": "refresh_stock"})
        self.assert_state(0,b)
        update("UPDATE sku SET requires_expiry=false WHERE id=(SELECT sku_id FROM offer WHERE id=%s)", b.offer)
        self.assertEqual(b.post().status_code, 201)
        with fixture_db() as db:
            self.assertEqual(dict(db.execute("SELECT id,held FROM lot WHERE offer_id=%s",(b.offer,))),
                             {b.lot: 0, second: 1, undated: 1})
        self.assert_state(1,b)

    def test_review_request_and_feasibility_edges(self):
        b = self.b
        actor = {"ode.synthetic_actor": SyntheticActor(b.actor)}
        for key in ("", "a,b", "s"*129, "bad\tkey"):
            self.assertEqual(b.post(key=key).status_code, 400)
        for fields in ({"method": "upi"}, {"cartVersion": True}, {"cartVersion": 2.5}, {"quoteId": 1}):
            self.assertEqual(b.post(**fields).status_code, 400)
        # Listing requires a verified customer channel, not the legacy checkout fixture.
        self.assertEqual(Client().get("/v1/orders", **actor).status_code, 401)
        self.assertEqual(Client().put("/v1/orders", **actor).status_code, 405)
        self.assertEqual(Client().post("/v1/orders", "{}", content_type="text/plain",
                                       HTTP_IDEMPOTENCY_KEY="valid", **actor).status_code, 400)
        update("UPDATE quote SET locality='other' WHERE id=%s", b.quote)
        self.assertEqual(b.post().json(), {"error": "refresh_slot"})
        b.quote = b.new_quote(b.cart, b.customer, eta=NOW+timedelta(minutes=9))
        self.assertEqual(b.post().json(), {"error": "refresh_slot"})
        update("UPDATE slot SET starts_at=%s WHERE id=%s", NOW.replace(hour=5), b.slot)
        b.quote = b.new_quote(b.cart,b.customer)
        self.assertEqual(b.post().json(), {"error": "refresh_slot"})
        self.assert_state(0)

    def test_review_retryable_sql_errors(self):
        # Generate real PostgreSQL SQLSTATEs without relying on nondeterministic victim selection.
        for state in ("40001","55P03"):
            def abort(cur, *args):
                cur.execute(f"DO $$ BEGIN RAISE EXCEPTION 'private fixture' USING ERRCODE='{state}'; END $$")

            with patch.object(checkout, "write_order", abort):
                response = self.b.post()
            self.assertEqual(response.status_code, 503)
            self.assertEqual(set(response.json()), {"error","reference"})
            self.assertEqual(response.json()["error"], "unavailable")
            self.assertNotIn(b"private fixture", response.content)
            self.assert_state(0)
        self.assertEqual(self.b.post().status_code, 201)
        self.assert_state(1)

    @override_settings(M1_COD_CAP=2)
    def test_mv08_cap(self):
        b = Basket(stock=4)
        self.assertEqual(b.post().status_code, 201)
        _, q1 = b.new_cart()
        _, q2 = b.new_cart()
        calls = [lambda: b.post(key="cap-a",quote=q1), lambda: b.post(key="cap-b",quote=q2)]
        results = race(*calls)
        self.assertEqual(sorted(r.status_code for r in results), [201,409])
        winner = next(i for i,r in enumerate(results) if r.status_code==201)
        self.assertEqual(calls[winner]().status_code, 200)
        self.assertEqual(calls[1-winner]().json(), {"error":"active_order_limit"})
        self.assert_state(2,b)
        # Free the allowance through the real cancellation boundary. A bare
        # UPDATE to 'delivered' is no longer a valid synthetic shortcut.
        order = results[winner].json()["orderId"]
        cancelled = Client().post(f"/v1/orders/{order}/cancel", {"expectedVersion":1},
                                  content_type="application/json", HTTP_IDEMPOTENCY_KEY="cap-release",
                                  **{"ode.synthetic_actor":SyntheticActor(b.actor), "ode.clock":lambda:NOW})
        self.assertEqual(cancelled.status_code,200)
        self.assertEqual(calls[1-winner]().status_code, 201)
        with fixture_db() as db:
            self.assertEqual(db.execute("SELECT state FROM purchase WHERE slot_id=%s ORDER BY state",
                                        (b.slot,)).fetchall(), [("cancelled",),("received",),("received",)])
            self.assertEqual(db.execute("SELECT held FROM lot WHERE id=%s",(b.lot,)).fetchone()[0],2)
            self.assertEqual(db.execute("SELECT booked FROM slot WHERE id=%s",(b.slot,)).fetchone()[0],2)
            self.assertEqual(db.execute("""SELECT disposition FROM reservation WHERE lot_id=%s
                                          ORDER BY disposition""",(b.lot,)).fetchall(),
                             [("held",),("held",),("released",)])
