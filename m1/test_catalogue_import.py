"""N1B integration tests: multilingual CSV import, immutable SKU codes, pricing,
cross-site isolation, restart persistence and full delivered-order stock lifecycle.

Runs against fresh isolated PostgreSQL clusters only. Never touches .ode-local.
"""
from contextlib import contextmanager
import csv
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from uuid import UUID, uuid4

import psycopg
from psycopg import sql
import pyotp

from . import local_owner
from .checkout import Denied
from .db_grants import owner_grants, runtime_grants
from .sandbox import PG, ROOT

BAYAD, ODE, SHOP_A, SHOP_B, SHOP_C = [UUID(int=i) for i in (201, 202, 203, 204, 205)]
BAYAD_NAME = "Bayad, Aravalli, Gujarat"
ODE_NAME = "Ode, Anand, Gujarat"
SAMPLE_CSV = ROOT / "docs/templates/catalogue-sample.csv"
HEADER = [
    "sku_code", "name_en", "name_gu", "name_hi", "brand", "category", "aliases",
    "pack", "variant", "requires_expiry", "selling_price_inr", "mrp_inr",
    "fee_eligible", "listed", "initial_verified_stock",
]


def make_csv(rows: list[list[str]], *, bom: bool = False, header: list[str] | None = None) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(HEADER if header is None else header)
    writer.writerows(rows)
    return buf.getvalue().encode("utf-8-sig" if bom else "utf-8")


def hundred_rows() -> list[list[str]]:
    out = []
    for i in range(1, 101):
        price = "99.50" if i == 1 else ("40" if i % 3 == 0 else "120.00")
        mrp = "120.00" if i == 1 else ("50" if i % 3 == 0 else "135.00")
        out.append([
            f"SYN-{i:03d}", f"Synthetic Item {i}", f"નમૂનો વસ્તુ {i}", f"नमूना वस्तु {i}",
            "Fixture Brand", "Staples", f"alias{i}|namuno{i}", "500 g", "Std",
            "false", price, mrp, "true", "true", "10",
        ])
    return out


@contextmanager
def cluster():
    folder = Path(tempfile.mkdtemp(dir=ROOT / ".tmp", prefix="n1b-test-"))
    data = folder / "data"
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("PG", "ODE_", "DJANGO_"))}
    env.update(ODE_LOCAL_MODE="synthetic-owner", ODE_LOCAL_SITE=str(BAYAD))
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    state = {k: secrets.token_hex(32) for k in ("admin", "provision", "django", "key", "password")}
    state.update(seed=pyotp.random_base32(), data=str(data), port=port, folder=str(folder))
    init = folder / "init-password"
    init.write_text(state["admin"], encoding="ascii")
    try:
        subprocess.run([PG / "initdb.exe", "-D", data, "-U", local_owner.ADMIN, "-A", "scram-sha-256",
                        "--pwfile", init, "--locale=C", "--encoding=UTF8"], env=env, check=True)
    finally:
        init.unlink(missing_ok=True)
    ctl = [PG / "pg_ctl.exe", "-D", data, "-w"]

    def start():
        subprocess.run([*ctl, "-l", folder / "server.log", "-o", f"-h 127.0.0.1 -p {port}", "start"],
                       env=env, check=True)

    def stop():
        subprocess.run([*ctl, "-m", "fast", "stop"], env=env, check=True)

    def child(name, **extra):
        subprocess.run([sys.executable, "-m", "m1.test_catalogue_import", name],
                       env=env | extra, input=json.dumps(state), text=True, check=True)

    start()
    try:
        yield state, child, start, stop
    finally:
        stop()
        print("Stopped isolated N1B cluster:", folder, flush=True)


def admin(state, name):
    return psycopg.connect(host="127.0.0.1", port=state["port"], user=local_owner.ADMIN,
                           password=state["admin"], dbname=name, autocommit=True)


def run():
    # 1. Pure parser unit checks (no DB required)
    unit_result = unittest.TextTestRunner(verbosity=2).run(
        unittest.defaultTestLoader.loadTestsFromTestCase(ParserTests)
    )
    if not unit_result.wasSuccessful():
        raise SystemExit(1)

    # 2. Persistent owner DB cluster: 100 rows, repeat, rollback, rename, cross-site, privileges, restart
    with cluster() as (state, child, start, stop):
        child("migrate")
        with admin(state, local_owner.DATABASE) as db:
            for role in ("ode_checkout", "ode_operator"):
                assert db.execute("""SELECT has_schema_privilege(%s,'ode_setup','USAGE'),
                    has_table_privilege(%s,'ode_setup.event','SELECT,INSERT,UPDATE,DELETE'),
                    has_column_privilege(%s,'product','names','INSERT,UPDATE'),
                    has_column_privilege(%s,'sku','code','INSERT,UPDATE'),
                    has_function_privilege(%s,'ode_setup.init_stock(uuid,uuid,uuid,integer)','EXECUTE'),
                    has_function_privilege(%s,'ode_setup.adjust_stock(uuid,uuid,uuid,integer,text)','EXECUTE'),
                    has_function_privilege(%s,'ode_setup.set_free_stock(uuid,uuid,uuid,integer,integer,bigint,text)','EXECUTE'),
                    has_function_privilege(%s,'ode_setup.stock_summary(uuid)','EXECUTE'),
                    has_table_privilege(%s,'ode_setup.stock_receipt','SELECT,INSERT,UPDATE,DELETE')""",
                    (role,) * 9).fetchone() == (False,) * 9
            assert db.execute("""SELECT has_column_privilege('ode_provision','partner_verified_stock','units','INSERT,UPDATE'),
                has_column_privilege('ode_provision','sku','code','UPDATE'),
                has_column_privilege('ode_provision','sku','pack','UPDATE'),
                has_column_privilege('ode_provision','sku','variant','UPDATE'),
                has_column_privilege('ode_provision','sku','requires_expiry','UPDATE'),
                has_column_privilege('ode_provision','product','image_path','INSERT,UPDATE'),
                has_table_privilege('ode_provision','ode_setup.event','SELECT,UPDATE,DELETE'),
                has_table_privilege('ode_provision','ode_setup.stock_receipt','SELECT,INSERT,UPDATE,DELETE'),
                has_function_privilege('public','ode_setup.protect_sku_code()','EXECUTE')""").fetchone() == (False,) * 9
        child("persist")
        stop()
        start()
        child("after_restart")

    # 3. Disposable ordering cluster: full delivery-with-proof + price edit + re-import + stock-add/free + gu/hi alias search
    with cluster() as (state, child, _, _):
        runtime = secrets.token_hex(32)
        with admin(state, "postgres") as db:
            db.execute("CREATE DATABASE ode_m1_test")
            for role, pw in (("ode_fixture", state["admin"]), ("ode_provision", state["provision"]),
                             ("ode_checkout", runtime)):
                db.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(role), sql.Literal(pw)))
        child("test-migrate")
        with admin(state, "ode_m1_test") as db:
            runtime_grants(db, workforce=True, combined=False)
            owner_grants(db)
        child("lifecycle", DJANGO_SETTINGS_MODULE="m1.settings", ODE_M1_SYNTHETIC="disposable",
              ODE_M1_AUTH_MODE="local_test", ODE_M1_AUTH_KEY=secrets.token_hex(32), ODE_M2_STAFF="fixture",
              ODE_M1_PORT=str(state["port"]), ODE_M1_ROLE="ode_checkout", ODE_M1_PASSWORD=runtime,
              ODE_WORKFORCE_ADMIN_PASSWORD=state["provision"], ODE_M1_FIXTURE_PASSWORD=state["admin"],
              ODE_WORKFORCE_ACTIVE="local", ODE_WORKFORCE_KEYS=json.dumps({"local": state["key"]}))


class ParserTests(unittest.TestCase):
    def test_sample_csv_parses_with_bom(self):
        self.assertTrue(SAMPLE_CSV.read_bytes().startswith(b"\xef\xbb\xbf"))
        from . import catalogue_import
        parsed, errors, _ = catalogue_import.parse_csv_bytes(SAMPLE_CSV.read_bytes())
        self.assertEqual(errors, [])
        self.assertEqual(len(parsed), 11)
        codes = {r.sku_code for r in parsed}
        self.assertIn("BASMATI-RICE-1KG", codes)
        self.assertIn("BASMATI-RICE-5KG", codes)
        rice = next(r for r in parsed if r.sku_code == "BASMATI-RICE-1KG")
        self.assertEqual((rice.unit_paise, rice.mrp_paise, rice.initial_verified_stock), (9950, 12000, 100))

    def test_exact_inr_prices_and_rejections(self):
        from . import provision
        for raw, expected in (("40", 4000), ("99.5", 9950), ("99.50", 9950), ("120.00", 12000), ("0.50", 50)):
            self.assertEqual(provision.rupees_to_paise(raw), expected)
        for bad in ("0", "-10", "₹40", "1,200", "40.125", "1e2", "40.", ".50", "+40", "NaN", ""):
            with self.assertRaises(ValueError, msg=bad):
                provision.rupees_to_paise(bad)

    def test_invalid_headers_duplicates_formulas_and_last_row(self):
        from . import catalogue_import
        # Duplicate sku_code (case-insensitive)
        rows = hundred_rows()[:2]
        rows[1][0] = rows[0][0].lower()
        _, errs, _ = catalogue_import.parse_csv_bytes(make_csv(rows))
        self.assertTrue(any("Duplicate sku_code" in e["message"] for e in errs))
        # Invalid last row
        rows = hundred_rows()
        rows[-1][10] = "150.00"  # > mrp 135.00
        _, errs, _ = catalogue_import.parse_csv_bytes(make_csv(rows))
        self.assertEqual(len(errs), 1)
        self.assertEqual(errs[0]["row"], 101)
        # Missing column / duplicate column / unknown column
        _, errs, _ = catalogue_import.parse_csv_bytes(make_csv([], header=HEADER[:-2]))
        self.assertTrue(any("missing" in e["message"] for e in errs))
        _, errs, _ = catalogue_import.parse_csv_bytes(make_csv([], header=HEADER + ["listed"]))
        self.assertTrue(any("Duplicate" in e["message"] for e in errs))
        _, errs, _ = catalogue_import.parse_csv_bytes(make_csv([], header=HEADER + ["extra_col"]))
        self.assertTrue(any("unknown" in e["message"] for e in errs))
        # Formula injection prefix, bad bool, bad stock
        bad = hundred_rows()[0]
        bad[1] = "=CMD|'/C calc'"
        bad[9] = "yes"
        bad[14] = "-1"
        _, errs, _ = catalogue_import.parse_csv_bytes(make_csv([bad]))
        self.assertGreaterEqual(len(errs), 3)
        # Row limit
        too_many = [[f"BIG-{i:04d}", "Item", "", "", "", "", "", "1 pack", "", "false", "10", "10", "true", "true", ""]
                    for i in range(1001)]
        _, errs, _ = catalogue_import.parse_csv_bytes(make_csv(too_many))
        self.assertTrue(any("1000" in e["message"] for e in errs))

    def test_n1b03_ascii_identifiers_and_n1b04_strict_csv_bounds(self):
        import tempfile
        from . import catalogue_import, provision
        # N1B-03: reject non-ASCII ligatures/dotless-i BEFORE uppercasing; keep ASS and AI distinct
        for bad_code in ("Aß", "Aı", "aß-1", "aı-1", "ક-1", "AB CD"):
            with self.assertRaises(ValueError, msg=bad_code):
                provision.sku_code(bad_code)
            row = hundred_rows()[0]
            row[0] = bad_code
            _, errs, _ = catalogue_import.parse_csv_bytes(make_csv([row]))
            self.assertTrue(any(e["field"] == "sku_code" for e in errs), bad_code)
        self.assertEqual(provision.sku_code("ass"), "ASS")
        self.assertEqual(provision.sku_code("ai"), "AI")
        self.assertNotEqual(provision.sku_code("ass"), provision.sku_code("ai"))
        for bad_ref in ("REC-ß", "REC ı", "x", "A" * 65, "=BAD"):
            with self.assertRaises(ValueError, msg=bad_ref):
                provision.receipt_ref(bad_ref)
        self.assertEqual(provision.receipt_ref("REC-2026:01"), "REC-2026:01")

        # N1B-04: malformed quoted price "9"9.50, unclosed "100, 131073-char field, oversized file, malformed last row
        hdr = ",".join(HEADER) + "\n"
        base_ok = 'OK-1,Item,,,,,,1 kg,,false,50,60,true,true,\n'
        for name, raw in (
            ("bad_quote", (hdr + 'BAD-1,Item,,,,,,1 kg,,false,"9"9.50,120,true,true,\n').encode("utf-8")),
            ("unclosed_quote", (hdr + 'BAD-2,Item,,,,,,1 kg,,false,"100,120,true,true,\n').encode("utf-8")),
            ("huge_field", (hdr + f'BAD-3,{"x" * 131073},,,,,,1 kg,,false,50,60,true,true,\n').encode("utf-8")),
            ("malformed_last", (hdr + base_ok + 'BAD-4,Item,,,,,,1 kg,,false,"9"9.50,120,true,true,\n').encode("utf-8")),
        ):
            parsed, errs, _ = catalogue_import.parse_csv_bytes(raw)
            self.assertTrue(errs, f"Expected error for {name}")
            self.assertTrue(any(e["field"] in ("file", "row") for e in errs), (name, errs))
        # Bounded file read rejects > MAX_BYTES without allocating entire multi-MB payload
        with tempfile.TemporaryDirectory() as tmp:
            oversized = Path(tmp) / "oversized.csv"
            oversized.write_bytes(b"a" * (catalogue_import.MAX_BYTES + 128))
            bounded = catalogue_import._read_bounded(oversized)
            self.assertEqual(len(bounded), catalogue_import.MAX_BYTES + 1)
            _, errs, _ = catalogue_import.parse_csv_bytes(bounded)
            self.assertTrue(any("exceeds" in e["message"] for e in errs))


def phase(name, state):
    local_owner.DATA = Path(state["data"])
    if name == "test-migrate":
        from django.conf import settings
        settings.configure(INSTALLED_APPS=["m1"], USE_TZ=True, DATABASES={"default": {
            **local_owner.database(state["port"], local_owner.ADMIN, state["admin"]), "NAME": "ode_m1_test"}})
        local_owner.django.setup()
        local_owner.call_command("migrate", interactive=False, verbosity=0)
    elif name == "migrate":
        with patch.object(local_owner, "getpass", side_effect=[state["admin"], state["provision"]]), \
                patch.object(sys.stdin, "isatty", return_value=True):
            sys.argv[1:] = ["migrate"]
            local_owner.main()
    else:
        from django.conf import settings
        if name == "lifecycle":
            local_owner.django.setup()
            settings.ODE_OWNER_SITE = BAYAD
        else:
            port = local_owner.local_port()
            with patch.object(local_owner, "getpass", side_effect=[state["provision"], state["django"], state["key"]]):
                local_owner.configure_console(port)
        from django.db import connections
        try:
            N1BProof.state = state
            result = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite([N1BProof(name)]))
            if not result.wasSuccessful():
                raise SystemExit(1)
        finally:
            connections.close_all()


class N1BProof(unittest.TestCase):
    def setUp(self):
        self.instant = datetime(2026, 12, 8, 6, 30, tzinfo=timezone.utc) + timedelta(days={
            "persist": 0, "after_restart": 1, "lifecycle": 0}[self._testMethodName])
        self.enterContext(patch("m1.workforce.timezone.now", side_effect=lambda: self.instant))
        self.auth = pyotp.TOTP(self.state["seed"])

    def cmd(self, line, *hidden):
        with patch.object(local_owner, "getpass", side_effect=hidden), patch("builtins.input", return_value="owner"):
            return local_owner.execute(line)

    def owner_cmd(self, line, *hidden):
        self.instant += timedelta(seconds=31)
        return self.cmd(line, *hidden, self.state["password"], self.auth.at(self.instant))

    def owner_apply(self, seller, path, *, update_master=False, expected_master_hash=None):
        from . import catalogue_import
        self.instant += timedelta(seconds=31)
        return catalogue_import.apply_import("owner", self.state["password"], self.auth.at(self.instant),
                                             seller, path, update_master=update_master,
                                             expected_master_hash=expected_master_hash)

    def write_tmp_csv(self, name: str, data: bytes) -> Path:
        path = Path(self.state["folder"]) / name
        path.write_bytes(data)
        return path

    def bootstrap_owner(self):
        inv = secrets.token_urlsafe(32)
        self.cmd("bootstrap owner", inv)
        if self._testMethodName == "lifecycle":
            from django.db import connection, transaction
            from . import workforce
            with transaction.atomic(), connection.cursor() as cur:
                setup, session = workforce.authenticate(cur, "activate", {
                    "login": "owner", "invitation": inv, "password": self.state["password"]}, "")
                self.auth = pyotp.TOTP(setup["setupKey"])
                workforce.authenticate(cur, "confirm", {"code": self.auth.at(self.instant)}, session)
            return
        self.cmd("enrol owner", inv, self.state["password"], self.state["seed"], self.auth.at(self.instant))

    def persist(self):
        from . import catalogue_import
        self.bootstrap_owner()
        self.owner_cmd(f'area "{BAYAD_NAME}" "Bayad Godown" on')
        self.owner_cmd("slot 2026-12-08 10")
        self.owner_cmd(f'shop {SHOP_A} "Shop A" 12 4 on')
        self.owner_cmd(f'shop {SHOP_B} "Shop B" 12 4 on')

        # Unauthorized vendor cannot apply CSV import
        v_inv = secrets.token_urlsafe(32)
        self.owner_cmd("create alpha", v_inv)
        self.owner_cmd(f"grant alpha vendor {SHOP_A}")
        v_pw = secrets.token_urlsafe(32)
        v_totp = pyotp.TOTP(pyotp.random_base32())
        self.cmd("enrol alpha", v_inv, v_pw, v_totp.secret, v_totp.at(self.instant))
        self.instant += timedelta(seconds=31)
        with self.assertRaises(Denied) as exc:
            catalogue_import.apply_import("alpha", v_pw, v_totp.at(self.instant), SHOP_A, SAMPLE_CSV)
        self.assertEqual(exc.exception.body["error"], "owner_required")

        # Dry-run on 100-row UTF-8-BOM CSV makes zero DB writes
        f100 = self.write_tmp_csv("hundred.csv", make_csv(hundred_rows(), bom=True))
        dry = catalogue_import.dry_run_import(SHOP_A, f100)
        self.assertEqual((dry["sku_created"], dry["offer_created"], dry["stock_initialized"]), (100, 100, 100))
        with admin(self.state, local_owner.DATABASE) as db:
            for tbl in ("product", "sku", "offer", "partner_verified_stock"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {tbl}").fetchone()[0], 0)
            self.assertEqual(db.execute("SELECT count(*) FROM ode_setup.event WHERE action='import'").fetchone()[0], 0)

        # Apply 100 rows inside ONE owner_action MFA code
        applied = self.owner_apply(SHOP_A, f100)
        self.assertEqual((applied["rows"], applied["sku_created"], applied["offer_created"], applied["stock_initialized"]),
                         (100, 100, 100, 100))

        # Repeat identical import: zero duplicates, zero stock overwrites
        repeat = self.owner_apply(SHOP_A, f100)
        self.assertEqual((repeat["sku_unchanged"], repeat["offer_unchanged"], repeat["stock_ignored_existing"]),
                         (100, 100, 100))
        with admin(self.state, local_owner.DATABASE) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM sku").fetchone()[0], 100)
            self.assertEqual(db.execute("SELECT count(*) FROM offer").fetchone()[0], 100)

        # DB-level rollback when last row fails conflict check (0 new rows committed)
        new_plus_bad = [[
            "NEW-OK-01", "New Good", "", "", "", "", "", "1 kg", "", "false", "50", "60", "true", "true", "5",
        ], [
            "SYN-001", "Renamed", "નમૂનો", "नमूना", "Fixture Brand", "Staples", "alias1|namuno1",
            "500 g", "Std", "false", "99.50", "120.00", "true", "true", "",
        ]]
        fbad = self.write_tmp_csv("bad-last.csv", make_csv(new_plus_bad))
        with self.assertRaises(catalogue_import.ImportRejected) as rej:
            self.owner_apply(SHOP_A, fbad)
        self.assertEqual(rej.exception.errors[0]["row"], 3)
        self.assertIn("master_conflict", rej.exception.errors[0]["message"])
        with admin(self.state, local_owner.DATABASE) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM sku WHERE code='NEW-OK-01'").fetchone()[0], 0)

        # Explicit rename via --update-master requires reviewed dry-run master_plan_hash & keeps SKU/product IDs
        before_ids = admin(self.state, local_owner.DATABASE).execute(
            "SELECT k.id,k.product_id FROM sku k WHERE k.code='SYN-001'"
        ).fetchone()
        renamed_row = hundred_rows()[0]
        renamed_row[1] = "Synthetic Item 1 Renamed"
        renamed_row[2] = "નવું નામ 1"
        fren = self.write_tmp_csv("rename.csv", make_csv([renamed_row]))
        # Missing hash rejected cleanly (zero writes)
        with self.assertRaises(Denied) as missing_h:
            self.owner_apply(SHOP_A, fren, update_master=True)
        self.assertEqual(missing_h.exception.body["error"], "stale_master")
        # Read-only dry-run reports affected sellers/sites and master_plan_hash
        preview = catalogue_import.dry_run_import(SHOP_A, fren, update_master=True)
        self.assertEqual(len(preview["master_changes"]), 1)
        self.assertEqual(len(preview["master_changes"][0]["affected_sellers"]), 1)
        self.assertIsNotNone(preview["master_plan_hash"])
        # Wrong hash rejected cleanly
        with self.assertRaises(Denied) as bad_h:
            self.owner_apply(SHOP_A, fren, update_master=True, expected_master_hash="0" * 64)
        self.assertEqual(bad_h.exception.body["error"], "stale_master")
        # P2-01 (CSV): modifying proposed replacement invalidates old approval hash
        changed_row = list(renamed_row)
        changed_row[1] = "Synthetic Item 1 Sneaky"
        fchg = self.write_tmp_csv("rename-sneaky.csv", make_csv([changed_row]))
        with self.assertRaises(Denied) as mod_h:
            self.owner_apply(SHOP_A, fchg, update_master=True, expected_master_hash=preview["master_plan_hash"])
        self.assertEqual(mod_h.exception.body["error"], "stale_master")
        # P2-01 (CSV): adding a second seller invalidates old approval hash
        with admin(self.state, local_owner.DATABASE) as db:
            tmp_offer = db.execute(
                "INSERT INTO offer(sku_id,seller_id,unit_paise,mrp_paise,eligible,listed) VALUES (%s,%s,10800,12000,true,true) RETURNING id",
                (before_ids[0], SHOP_B),
            ).fetchone()[0]
        with self.assertRaises(Denied) as add_s:
            self.owner_apply(SHOP_A, fren, update_master=True, expected_master_hash=preview["master_plan_hash"])
        self.assertEqual(add_s.exception.body["error"], "stale_master")
        # Preview with second seller included, then remove second seller -> old approval rejected!
        preview2 = catalogue_import.dry_run_import(SHOP_A, fren, update_master=True)
        self.assertEqual(len(preview2["master_changes"][0]["affected_sellers"]), 2)
        with admin(self.state, local_owner.DATABASE) as db:
            db.execute("DELETE FROM offer WHERE id=%s", (tmp_offer,))
        with self.assertRaises(Denied) as rem_s:
            self.owner_apply(SHOP_A, fren, update_master=True, expected_master_hash=preview2["master_plan_hash"])
        self.assertEqual(rem_s.exception.body["error"], "stale_master")
        # Unchanged approved plan succeeds cleanly
        ren = self.owner_apply(SHOP_A, fren, update_master=True, expected_master_hash=preview["master_plan_hash"])
        self.assertEqual((ren["sku_updated"], ren["offer_unchanged"]), (1, 1))
        with admin(self.state, local_owner.DATABASE) as db:
            self.assertEqual(db.execute("SELECT id,product_id FROM sku WHERE code='SYN-001'").fetchone(), before_ids)
            self.assertEqual(db.execute("SELECT label,names->>'gu' FROM product WHERE id=%s", (before_ids[1],)).fetchone(),
                             ("Synthetic Item 1 Renamed", "નવું નામ 1"))
            audit_details = db.execute("""SELECT details FROM ode_setup.event
                WHERE action='sku' AND reason='import_update_master' ORDER BY happened_at DESC LIMIT 1""").fetchone()[0]
            if isinstance(audit_details, str):
                audit_details = json.loads(audit_details)
            self.assertEqual(audit_details.get("operation"), "csv_update_master")
            self.assertEqual(audit_details.get("approval_hash"), preview["master_changes"][0]["approval_hash"])
            self.assertTrue(audit_details.get("affected_sellers"))
            self.assertTrue(audit_details.get("affected_sites"))
            # Immutable sku.code trigger check
            with self.assertRaises(psycopg.errors.CheckViolation):
                db.execute("UPDATE sku SET code='HACKED' WHERE code='SYN-001'")

        # Cannot change pack size even with --update-master
        pack_chg = list(renamed_row)
        pack_chg[7] = "1 kg"
        with self.assertRaises(catalogue_import.ImportRejected) as rej2:
            self.owner_apply(SHOP_A, self.write_tmp_csv("pack.csv", make_csv([pack_chg])), update_master=True)
        self.assertIn("sku_conflict", rej2.exception.errors[0]["message"])

        # Same SKU at Shop B with independent price does not modify Shop A or master
        shopb_row = list(renamed_row)
        shopb_row[10] = "108.50"
        res_b = self.owner_apply(SHOP_B, self.write_tmp_csv("shopb.csv", make_csv([shopb_row])))
        self.assertEqual((res_b["sku_unchanged"], res_b["offer_created"]), (1, 1))
        with admin(self.state, local_owner.DATABASE) as db:
            prices = dict(db.execute("""SELECT o.seller_id,o.unit_paise FROM offer o
                JOIN sku k ON k.id=o.sku_id WHERE k.code='SYN-001'""").fetchall())
            self.assertEqual(prices, {SHOP_A: 9950, SHOP_B: 10850})

        # Import sample CSV (11 products, including 1 kg & 5 kg Basmati Rice distinct)
        samp = self.owner_apply(SHOP_A, SAMPLE_CSV)
        self.assertEqual((samp["sku_created"], samp["offer_created"], samp["stock_initialized"]), (11, 11, 11))

        # Audit events persisted (import, sku, offer, stock)
        with admin(self.state, local_owner.DATABASE) as db:
            actions = {r[0] for r in db.execute("SELECT DISTINCT action FROM ode_setup.event").fetchall()}
            self.assertTrue({"import", "sku", "offer", "stock"}.issubset(actions))

    def after_restart(self):
        from django.conf import settings
        from django.test import override_settings
        from . import catalogue_import
        view = self.owner_cmd("show")
        self.assertEqual(view["area"]["locality"], BAYAD_NAME)
        self.assertEqual(len(view["offers"]), 112)  # 100 + 1 Shop B + 11 sample
        codes = {o["sku_code"] for o in view["offers"]}
        self.assertIn("BASMATI-RICE-1KG", codes)
        self.assertIn("BASMATI-RICE-5KG", codes)
        # Cross-site Ode isolation in same DB
        with override_settings(ODE_OWNER_SITE=ODE):
            self.owner_cmd(f'area "{ODE_NAME}" "Ode Godown" on')
            self.owner_cmd("slot 2026-12-08 5")
            self.owner_cmd(f'shop {SHOP_C} "Ode Shop" 15 5 on')
            with self.assertRaises(Denied):
                self.owner_apply(SHOP_A, SAMPLE_CSV)
            ode_sample = self.write_tmp_csv("ode-soap.csv", make_csv([
                ["SOAP-100G", "Bath Soap", "સાબુ", "साबुन", "Fictional Care", "Personal Care",
                 "sabun|soap|nahvanu", "100 g", "Neem", "false", "38.00", "40.00", "true", "true", "12"]
            ]))
            ode_res = self.owner_apply(SHOP_C, ode_sample)
            self.assertEqual((ode_res["sku_unchanged"], ode_res["offer_created"], ode_res["stock_initialized"]), (1, 1, 1))
            ode_view = self.owner_cmd("show")
            self.assertEqual([o["unit_paise"] for o in ode_view["offers"]], [3800])
            # P2-01 (console): sku-meta-preview binds proposed metadata, IDs, op, site & affected sellers/sites
            meta_prev = self.owner_cmd('sku-meta-preview SOAP-100G "Bath Soap Fresh" "સાબુ" "साबुन" "Fictional Care" "Personal Care" "sabun|soap"')
            self.assertEqual(len(meta_prev["affected_sites"]), 2)
            self.assertEqual(len(meta_prev["affected_sellers"]), 2)
            self.assertEqual(meta_prev["operation"], "sku_meta")
            # Modified proposed replacement rejected with preview approval_hash
            with self.assertRaises(Denied) as stale_mod:
                self.owner_cmd(f'sku-meta SOAP-100G "Other Soap" "સાબુ" "साबुन" "Fictional Care" "Personal Care" "sabun|soap" {meta_prev["approval_hash"]}')
            self.assertEqual(stale_mod.exception.body["error"], "stale_master")
            # Removing Ode's offer invalidates preview hash
            with admin(self.state, local_owner.DATABASE) as db:
                ode_soap_offer = db.execute("""SELECT o.id FROM offer o JOIN sku k ON k.id=o.sku_id
                    WHERE k.code='SOAP-100G' AND o.seller_id=%s""", (SHOP_C,)).fetchone()[0]
                db.execute("DELETE FROM partner_verified_stock WHERE offer_id=%s", (ode_soap_offer,))
                db.execute("DELETE FROM offer WHERE id=%s", (ode_soap_offer,))
            with self.assertRaises(Denied) as stale_rem:
                self.owner_cmd(f'sku-meta SOAP-100G "Bath Soap Fresh" "સાબુ" "साबुन" "Fictional Care" "Personal Care" "sabun|soap" {meta_prev["approval_hash"]}')
            self.assertEqual(stale_rem.exception.body["error"], "stale_master")
            # Re-add Ode's offer (restoring exact membership); unchanged approved console plan succeeds!
            self.owner_cmd("offer-code " + str(SHOP_C) + " SOAP-100G 38.00 40.00 on on")
            with admin(self.state, local_owner.DATABASE) as db:
                new_ode_off = db.execute("""SELECT o.id FROM offer o JOIN sku k ON k.id=o.sku_id
                    WHERE k.code='SOAP-100G' AND o.seller_id=%s""", (SHOP_C,)).fetchone()[0]
                db.execute("INSERT INTO partner_verified_stock(offer_id,units) VALUES (%s,12)", (new_ode_off,))
            applied_meta = self.owner_cmd(f'sku-meta SOAP-100G "Bath Soap Fresh" "સાબુ" "साबुन" "Fictional Care" "Personal Care" "sabun|soap" {meta_prev["approval_hash"]}')
            self.assertEqual(applied_meta["label"], "Bath Soap Fresh")
            # Restore original label using fresh preview for clean stock-add check below
            rest_prev = self.owner_cmd('sku-meta-preview SOAP-100G "Bath Soap" "સાબુ" "साबुन" "Fictional Care" "Personal Care" "sabun|soap|nahvanu"')
            self.owner_cmd(f'sku-meta SOAP-100G "Bath Soap" "સાબુ" "साबुन" "Fictional Care" "Personal Care" "sabun|soap|nahvanu" {rest_prev["approval_hash"]}')
            # Cross-site stock-add on Bayad offer fails cleanly without disclosing receipts
            bayad_offer = next(o["id"] for o in view["offers"] if o["sku_code"] == "SOAP-100G")
            with self.assertRaises(Denied) as cross_exc:
                self.owner_cmd(f"stock-add {bayad_offer} 10 SITE-ISO-1")
            self.assertEqual(cross_exc.exception.status, 404)
            # Same receipt ref works independently on Ode's own offer (site isolation)
            ode_offer = new_ode_off
            iso_ok = self.owner_cmd(f"stock-add {ode_offer} 3 SITE-ISO-1")
            self.assertEqual((iso_ok["status"], iso_ok["replayed"], iso_ok["units"]), ("applied", False, 15))
            iso_replay = self.owner_cmd(f"stock-add {ode_offer} 3 SITE-ISO-1")
            self.assertEqual((iso_replay["status"], iso_replay["replayed"], iso_replay["units"]), ("replayed", True, 15))
        with admin(self.state, local_owner.DATABASE) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM sku WHERE code='SOAP-100G'").fetchone()[0], 1)

    def lifecycle(self):
        from django.test import Client
        from . import catalogue_import, partner
        from .fixture import NOW
        from .identity import LOGIN, mailbox
        from .lock_fixture import observe_overlap
        from .packing_fixture import checked, post
        from .urls import LocalSessionChannel, SyntheticStaff

        self.bootstrap_owner()
        self.owner_cmd(f'area "{ODE_NAME}" "Ode Godown" on')
        self.owner_cmd("slot 2026-12-08 10")
        self.owner_cmd(f'shop {SHOP_A} "Ode Kirana" 10 5 on')
        v_inv = secrets.token_urlsafe(32)
        alpha_id = self.owner_cmd("create alpha", v_inv)
        self.owner_cmd(f"grant alpha vendor {SHOP_A}")
        m_inv = secrets.token_urlsafe(32)
        mgr_id = self.owner_cmd("create manager", m_inv)
        self.owner_cmd(f"grant manager manager {BAYAD}")
        r_inv = secrets.token_urlsafe(32)
        rider_id = self.owner_cmd("create rider", r_inv)
        self.owner_cmd(f"grant rider rider {BAYAD}")

        # Load Basmati Rice (100 verified) + Unverified Soap (blank initial stock)
        csv_path = self.write_tmp_csv("life.csv", make_csv([
            ["BASMATI-RICE-1KG", "Basmati Rice", "બાસમતી ચોખા", "बासमती चावल", "Fictional Mill", "Grains",
             "chokha|rice|basmati", "1 kg", "Regular", "false", "99.50", "120.00", "true", "true", "100"],
            ["SOAP-100G", "Bath Soap", "સાબુ", "साबुन", "Fictional Care", "Personal Care",
             "sabun|soap|nahvanu", "100 g", "Neem", "false", "35", "40", "true", "true", ""],
        ], bom=True))
        self.owner_apply(SHOP_A, csv_path)
        offers = {o["sku_code"]: o["id"] for o in self.owner_cmd("show")["offers"]}
        rice_offer, soap_offer = offers["BASMATI-RICE-1KG"], offers["SOAP-100G"]

        def staff_client(actor):
            return Client(**{"ode.staff_actor": SyntheticStaff(actor), "ode.clock": lambda: NOW})

        buyer = Client(**{"ode.local_session": LocalSessionChannel(), "ode.clock": lambda: NOW})
        phone = "+12025550191"
        ch = checked(post(buyer, "/v1/auth/customer/challenges", {"phone": phone, "purpose": LOGIN}), 202)
        checked(post(buyer, "/v1/auth/customer/verify", {**ch, "code": mailbox.take(phone, ch["challengeId"])}), 200)
        alpha, mgr, rider = staff_client(alpha_id), staff_client(mgr_id), staff_client(rider_id)

        # Vendor reports zero -> blocked; then reports 150 on rice & 5 on soap
        checked(alpha.put(f"/v1/vendor/offers/{rice_offer}/availability",
                          {"expectedVersion": 0, "indicativeQuantity": 0}, content_type="application/json",
                          HTTP_IDEMPOTENCY_KEY=str(uuid4())), 200)
        cart0 = checked(post(buyer, "/v1/carts", {"siteId": str(BAYAD)}), 201)
        checked(post(buyer, f"/v1/carts/{cart0['cartId']}/items",
                     {"offerId": str(rice_offer), "quantity": 1, "cartVersion": 1}), 409)
        checked(alpha.put(f"/v1/vendor/offers/{rice_offer}/availability",
                          {"expectedVersion": 1, "indicativeQuantity": 150}, content_type="application/json",
                          HTTP_IDEMPOTENCY_KEY=str(uuid4())), 200)
        checked(alpha.put(f"/v1/vendor/offers/{soap_offer}/availability",
                          {"expectedVersion": 0, "indicativeQuantity": 5}, content_type="application/json",
                          HTTP_IDEMPOTENCY_KEY=str(uuid4())), 200)

        # Gujarati & Hindi alias search works cleanly after vendor availability report
        for lang, query, expected in (("gu", "chokha", "બાસમતી ચોખા"), ("gu", "ચોખા", "બાસમતી ચોખા"),
                                      ("hi", "चावल", "बासमती चावल"), ("gu", "sabun", "સાબુ"), ("gu", "સાબુ", "સાબુ")):
            hit = checked(buyer.get("/v1/catalogue", {"siteId": BAYAD, "source": "partner", "lang": lang, "q": query}), 200)
            self.assertEqual([i["name"] for i in hit["items"]], [expected])

        def place_order(offer_id, qty):
            c = checked(post(buyer, "/v1/carts", {"siteId": str(BAYAD)}), 201)
            c = checked(post(buyer, f"/v1/carts/{c['cartId']}/items",
                             {"offerId": str(offer_id), "quantity": qty, "cartVersion": c["cartVersion"]}), 200)
            q = checked(post(buyer, "/v1/quotes", {"cartId": c["cartId"], "cartVersion": c["cartVersion"],
                                                   "delivery": "immediate", "locality": ODE_NAME}), 201)
            return checked(post(buyer, "/v1/orders", {"quoteId": q["quoteId"], "cartVersion": q["cartVersion"],
                                                      "method": "cod"}, q["quoteId"]), 201)

        # Missing verified stock (soap) -> accept fails 409 stock_shortage
        s_ord = place_order(soap_offer, 1)
        self.assertEqual(checked(post(alpha, f"/v1/vendor/requests/{s_ord['orderId']}/accept",
                                      {"expectedVersion": 1, "prepMinutes": 5}, "acc-soap"), 409)["partnerState"],
                         "stock_shortage")
        checked(post(buyer, f"/v1/orders/{s_ord['orderId']}/cancel", {"expectedVersion": 2}, "can-soap"), 200)

        # Business example: 100 initial, 20 delivered -> 80 remaining -> receive 50 -> 130 free!
        ord1 = place_order(rice_offer, 20)
        oid = ord1["orderId"]
        # Accept 20 units (concurrent stock-add -90 trying ceiling 10 < 20 must fail and save NO receipt!)
        def bad_reduce():
            with self.assertRaises(Denied) as exc:
                self.owner_cmd(f"stock-add {rice_offer} -90 REJ-REF-1")
            self.assertEqual(exc.exception.body["error"], "below_committed_quantity")
        acc, _ = observe_overlap(self, partner, "lock_supply",
                                 lambda: post(alpha, f"/v1/vendor/requests/{oid}/accept",
                                              {"expectedVersion": 1, "prepMinutes": 5}, "acc-20"),
                                 bad_reduce)
        checked(acc, 200)
        # Verify rejected ref was NOT saved in stock_receipt, so reusing it for a valid -10 works later
        with admin(self.state, "ode_m1_test") as db:
            self.assertEqual(db.execute("SELECT count(*) FROM ode_setup.stock_receipt WHERE ref='REJ-REF-1'").fetchone()[0], 0)
        manifest = [{"offerId": str(rice_offer), "quantity": 20}]
        checked(post(alpha, f"/v1/vendor/requests/{oid}/ready",
                     {"expectedVersion": 2, "items": manifest, "packedAndChecked": True}, "rdy-20"), 200)
        checked(post(mgr, f"/v1/staff/delivery/orders/{oid}/assign",
                     {"expectedVersion": 3, "riderId": str(rider_id)}, "asg-20"), 200)
        checked(post(alpha, f"/v1/vendor/requests/{oid}/collection",
                     {"expectedVersion": 4, "riderId": str(rider_id), "items": manifest, "handedOver": True}, "rel-20"), 200)
        checked(post(rider, f"/v1/staff/delivery/tasks/{oid}/shop-pickup",
                     {"expectedVersion": 5, "items": manifest, "received": True}, "pck-20"), 200)
        due = checked(rider.get(f"/v1/staff/delivery/tasks/{oid}"), 200)["outstandingPaise"]
        self.assertEqual(due, 20 * 9950)  # >=25000 fee=0!
        col_ref, ho_ref = str(uuid4()), str(uuid4())
        checked(post(rider, f"/v1/staff/delivery/tasks/{oid}/collect",
                     {"expectedVersion": 6, "amountPaise": due, "collectionRef": col_ref}, col_ref), 200)
        code = checked(buyer.get(f"/v1/orders/{oid}/delivery-code"), 200)["code"]
        detail = checked(rider.get(f"/v1/staff/delivery/tasks/{oid}"), 200)
        proof_id = detail["proofId"] if "proofId" in detail else None
        if proof_id is None:
            with admin(self.state, "ode_m1_test") as db:
                proof_id = str(db.execute("SELECT proof_id FROM delivery_task WHERE order_id=%s", (oid,)).fetchone()[0])
        checked(post(rider, f"/v1/staff/delivery/tasks/{oid}/deliver",
                     {"expectedVersion": 7, "code": code, "proofId": proof_id}, "del-20"), 200)
        checked(post(mgr, f"/v1/staff/delivery/orders/{oid}/handover",
                     {"expectedVersion": 8, "actualPaise": due, "collectionRef": col_ref, "handoverRef": ho_ref}, ho_ref), 200)

        # Verify delivered order stock breakdown: ceiling=100, accepted_open=0, delivered=20, committed=20, free=80
        rice = next(o for o in self.owner_cmd("show")["offers"] if o["sku_code"] == "BASMATI-RICE-1KG")
        self.assertEqual((rice["ceiling"], rice["accepted_open"], rice["delivered"], rice["committed"], rice["free"]),
                         (100, 0, 20, 20, 80))

        # Re-import CSV with price change 99.50 -> 105.00 AND initial_verified_stock=100: NEVER restores sold units!
        re_csv = self.write_tmp_csv("reimport.csv", make_csv([
            ["BASMATI-RICE-1KG", "Basmati Rice", "બાસમતી ચોખા", "बासमती चावल", "Fictional Mill", "Grains",
             "chokha|rice|basmati", "1 kg", "Regular", "false", "105.00", "120.00", "true", "true", "100"],
        ]))
        rep = self.owner_apply(SHOP_A, re_csv)
        self.assertEqual((rep["offer_updated"], rep["stock_ignored_existing"]), (1, 1))
        rice = next(o for o in self.owner_cmd("show")["offers"] if o["sku_code"] == "BASMATI-RICE-1KG")
        self.assertEqual((rice["unit_paise"], rice["ceiling"], rice["delivered"], rice["free"]), (10500, 100, 20, 80))
        with admin(self.state, "ode_m1_test") as db:
            self.assertEqual(db.execute("SELECT unit_paise FROM charge WHERE order_id=%s AND kind='goods'", (oid,)).fetchone()[0], 9950)

        # Replenish +50 received packs via stock-add with stable receipt ref -> ceiling=150, delivered=20, free=130
        added = self.owner_cmd(f"stock-add {rice_offer} 50 REC-ADD-1")
        self.assertEqual((added["status"], added["replayed"], added["previous"], added["delta"], added["committed"], added["units"], added["free"]),
                         ("applied", False, 100, 50, 20, 150, 130))
        # Physical count reconciliation via stock-free with observed snapshot (150, 20) -> ceiling=145, free=125
        reconciled = self.owner_cmd(f"stock-free {rice_offer} 125 150 20 REC-FREE-1")
        self.assertEqual((reconciled["status"], reconciled["replayed"], reconciled["previous"], reconciled["committed"], reconciled["units"], reconciled["free"]),
                         ("applied", False, 150, 20, 145, 125))
        # N1B-01: 145 + 50 = 195; lost-reply retry with fresh MFA + same ref returns original receipt, ceiling stays 195
        with admin(self.state, "ode_m1_test") as db:
            ev_before = db.execute("SELECT count(*) FROM ode_setup.event WHERE action='stock' AND reason='physical_adjustment'").fetchone()[0]
        add_195 = self.owner_cmd(f"stock-add {rice_offer} 50 REC-ADD-195")
        self.assertEqual((add_195["status"], add_195["previous"], add_195["units"], add_195["free"]),
                         ("applied", 145, 195, 175))
        replay_195 = self.owner_cmd(f"stock-add {rice_offer} 50 REC-ADD-195")
        self.assertEqual((replay_195["status"], replay_195["replayed"], replay_195["previous"], replay_195["units"], replay_195["free"]),
                         ("replayed", True, 145, 195, 175))
        with admin(self.state, "ode_m1_test") as db:
            ev_after = db.execute("SELECT count(*) FROM ode_setup.event WHERE action='stock' AND reason='physical_adjustment'").fetchone()[0]
            self.assertEqual(ev_after, ev_before + 1)
        # Distinct second receipt of +50 reaches 245!
        add_245 = self.owner_cmd(f"stock-add {rice_offer} 50 REC-ADD-245")
        self.assertEqual((add_245["status"], add_245["previous"], add_245["units"], add_245["free"]),
                         ("applied", 195, 245, 225))
        # Replay original REC-ADD-195 AFTER intervening activity still returns original receipt (195, NOT 245)!
        late_replay = self.owner_cmd(f"stock-add {rice_offer} 50 REC-ADD-195")
        self.assertEqual((late_replay["status"], late_replay["replayed"], late_replay["units"], late_replay["free"]),
                         ("replayed", True, 195, 175))
        # Conflicting delta, conflicting operation, and cross-offer reuse all return 409 receipt_conflict
        for bad_cmd in (
            f"stock-add {rice_offer} 60 REC-ADD-195",
            f"stock-add {soap_offer} 50 REC-ADD-195",
            f"stock-free {rice_offer} 100 245 20 REC-ADD-195",
        ):
            with self.assertRaises(Denied) as exc:
                self.owner_cmd(bad_cmd)
            self.assertEqual(exc.exception.body["error"], "receipt_conflict")
        # Negative delta using previously rejected REJ-REF-1 succeeds and brings ceiling 245 -> 145 (free 125)
        neg = self.owner_cmd(f"stock-add {rice_offer} -100 REJ-REF-1")
        self.assertEqual((neg["status"], neg["previous"], neg["units"], neg["free"]), ("applied", 245, 145, 125))
        neg_rep = self.owner_cmd(f"stock-add {rice_offer} -100 REJ-REF-1")
        self.assertEqual((neg_rep["status"], neg_rep["replayed"], neg_rep["units"]), ("replayed", True, 145))
        # Concurrent identical stock-add with same ref (direct DB race via two independent connections)
        with admin(self.state, "ode_m1_test") as db:
            owner_id = db.execute("SELECT principal_id FROM workforce_account WHERE is_owner").fetchone()[0]
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        barrier = Barrier(2)
        def race_add():
            with psycopg.connect(host="127.0.0.1", port=self.state["port"], user="ode_provision",
                                 password=self.state["provision"], dbname="ode_m1_test", autocommit=True) as conn:
                barrier.wait()
                return conn.execute("SELECT status, replayed, units FROM ode_setup.adjust_stock(%s,%s,%s,%s,%s)",
                                    (owner_id, BAYAD, rice_offer, 10, "REC-RACE-1")).fetchone()
        with ThreadPoolExecutor(max_workers=2) as pool:
            r1, r2 = list(pool.map(lambda _: race_add(), range(2)))
        self.assertEqual(sorted([r1[0], r2[0]]), ["applied", "replayed"])
        self.assertEqual((r1[2], r2[2]), (155, 155))
        # Return ceiling cleanly to 145 before stale-recount test
        self.owner_cmd(f"stock-add {rice_offer} -10 REC-RESET-145")

        # N1B-02: ceiling 145, committed 20, free 125 -> accept 5 (committed=25, free=120)
        # Old observed (145, 20) submitting 125 MUST fail stale_stock and leave ceiling=145, free=120!
        ord2 = place_order(rice_offer, 5)
        checked(post(alpha, f"/v1/vendor/requests/{ord2['orderId']}/accept",
                     {"expectedVersion": 1, "prepMinutes": 5}, "acc-5"), 200)
        rice = next(o for o in self.owner_cmd("show")["offers"] if o["sku_code"] == "BASMATI-RICE-1KG")
        self.assertEqual((rice["accepted_open"], rice["delivered"], rice["free"], rice["observed"]),
                         (5, 20, 120, {"ceiling": 145, "committed": 25}))
        with self.assertRaises(Denied) as stale_exc:
            self.owner_cmd(f"stock-free {rice_offer} 125 145 20")
        self.assertEqual(stale_exc.exception.body["error"], "stale_stock")
        self.assertEqual(stale_exc.exception.body["current"], {"ceiling": 145, "committed": 25, "free": 120})
        # Replay of REC-FREE-1 (from before acceptance) returns original receipt cleanly without mutating live stock!
        free_rep = self.owner_cmd(f"stock-free {rice_offer} 125 150 20 REC-FREE-1")
        self.assertEqual((free_rep["status"], free_rep["replayed"], free_rep["units"], free_rep["free"]),
                         ("replayed", True, 145, 125))
        rice = next(o for o in self.owner_cmd("show")["offers"] if o["sku_code"] == "BASMATI-RICE-1KG")
        self.assertEqual((rice["ceiling"], rice["committed"], rice["free"]), (145, 25, 120))
        # Cancel releases commitment back to (145, 20, free=125); stale (145, 25) rejected; fresh (145, 20) succeeds
        checked(post(buyer, f"/v1/orders/{ord2['orderId']}/cancel", {"expectedVersion": 2}, "can-5"), 200)
        with self.assertRaises(Denied) as stale_cancel:
            self.owner_cmd(f"stock-free {rice_offer} 120 145 25")
        self.assertEqual(stale_cancel.exception.body["error"], "stale_stock")
        self.assertEqual(stale_cancel.exception.body["current"], {"ceiling": 145, "committed": 20, "free": 125})
        fresh_free = self.owner_cmd(f"stock-free {rice_offer} 125 145 20 REC-FRESH-1")
        self.assertEqual((fresh_free["status"], fresh_free["units"], fresh_free["free"]), ("applied", 145, 125))
        # Competing adjustment bumps ceiling 145 -> 155; stale (145, 20) rejected!
        self.owner_cmd(f"stock-add {rice_offer} 10 REC-COMPETE-1")
        with self.assertRaises(Denied) as stale_adj:
            self.owner_cmd(f"stock-free {rice_offer} 125 145 20")
        self.assertEqual(stale_adj.exception.body["error"], "stale_stock")
        self.assertEqual(stale_adj.exception.body["current"], {"ceiling": 155, "committed": 20, "free": 135})
        # Reset via stock-free with matching snapshot (155, 20) -> 145/125
        self.owner_cmd(f"stock-free {rice_offer} 125 155 20 REC-UNWIND-1")
        rice = next(o for o in self.owner_cmd("show")["offers"] if o["sku_code"] == "BASMATI-RICE-1KG")
        self.assertEqual((rice["accepted_open"], rice["delivered"], rice["free"], rice["ceiling"]), (0, 20, 125, 145))

        # Audit trail preserves import_initial, physical_adjustment and reconcile_free
        with admin(self.state, "ode_m1_test") as db:
            reasons = {r[0] for r in db.execute("SELECT reason FROM ode_setup.event WHERE action='stock'").fetchall()}
            self.assertTrue({"import_initial", "physical_adjustment", "reconcile_free"}.issubset(reasons))


if __name__ == "__main__":
    if len(sys.argv) == 1:
        run()
    else:
        phase(sys.argv[1], json.load(sys.stdin))
