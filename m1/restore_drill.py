"""Called only by the fresh-cluster runner; no source/destination URL or restore-in-place mode."""
from pathlib import Path
import json
import shutil
import time
import tempfile

import psycopg

from . import backup


def ledger(db):
    return db.execute("""SELECT p.id,p.state,t.state,t.expected_paise,r.seller_id,r.offer_id,
        d.phase,c.ref,c.rider_id,c.amount_paise,h.ref,h.manager_id,h.actual_paise
        FROM purchase p JOIN partner_request r ON r.order_id=p.id JOIN tender t ON t.order_id=p.id
        JOIN delivery_task d ON d.shop_order_id=p.id JOIN cod_collection c ON c.order_id=p.id
        JOIN cash_ack h ON h.collection_ref=c.ref ORDER BY p.id,c.ref,h.ref""").fetchall()


def workforce_snapshot(db):
    return [db.execute(query).fetchall() for query in (
        "SELECT principal_id,factor,last_step FROM workforce_account WHERE factor IS NOT NULL ORDER BY principal_id",
        "SELECT * FROM workforce_admin_event ORDER BY id",
        "SELECT * FROM workforce_security_event ORDER BY id",
        "SELECT * FROM workforce_recovery ORDER BY id",
        "SELECT p.id,p.enabled FROM principal p JOIN workforce_account a ON a.principal_id=p.id ORDER BY p.id",
    )]


def run(port, password, recovery):
    login = dict(host="127.0.0.1",port=port,user="ode_fixture",password=password)
    source = "ode_m1_test"
    with psycopg.connect(**login,dbname=source) as original:
        expected = ledger(original)
        workforce_before = workforce_snapshot(original)
        counts = original.execute("""SELECT
            (SELECT count(*) FROM workforce_session WHERE revoked_at IS NULL),
            (SELECT count(*) FROM workforce_session WHERE revoked_at IS NOT NULL),
            count(*) FILTER(WHERE a.invite_until>now()),count(*) FILTER(WHERE a.invite_until<=now()),
            count(*) FILTER(WHERE a.suspended),count(*) FILTER(WHERE NOT p.enabled)
            FROM workforce_account a JOIN principal p ON p.id=a.principal_id""").fetchone()
        if min(counts)<1 or not all(workforce_before) or not original.execute(
                "SELECT EXISTS(SELECT FROM staff_grant g JOIN workforce_account a USING(principal_id) WHERE g.ended_at IS NOT NULL)"
                ).fetchone()[0]:
            raise AssertionError("Missing populated workforce recovery evidence")
        if len(expected)!=1 or expected[0][1:4]!=("delivered","collected",9500) or expected[0][-1]!=9000:
            raise AssertionError("Expected a completed direct COD rehearsal and a short cash handover")
        if not original.execute("SELECT EXISTS (SELECT FROM customer_session WHERE revoked_at IS NULL)").fetchone()[0]:
            raise AssertionError("Missing session to exclude from the restore")

        snapshot = facts(original)

    target, seconds, age = roundtrip(login | {"dbname":source}, recovery, snapshot, expected, workforce_before)
    print(f"DRILL backup age={age:.2f}s restore={seconds:.2f}s local copy only; target={target.name}")
    print("PASS fenced logical restore: same order, seller and COD receipts; 9500 collected, "
          "9000 acknowledged, 500 outstanding. Both workforce keys and audit preserved; "
          "no restored sessions, usable invitations, active accounts or live grants.")


def quarantine(restored):
    # Restored grants are historical, not proof that a person is still authorized.
    restored.execute("UPDATE staff_grant SET ended_at=now() WHERE ended_at IS NULL")
    restored.execute("UPDATE vendor_grant SET ended_at=now() WHERE ended_at IS NULL")
    restored.execute("UPDATE login_subject SET recovery_hold=true, verifier=NULL, expires_at=NULL")
    restored.execute("UPDATE workforce_account SET suspended=true,invitation=NULL,invite_until=NULL")
    if restored.execute("""SELECT EXISTS (SELECT FROM customer_session)
        OR EXISTS (SELECT FROM workforce_session)
        OR EXISTS (SELECT FROM workforce_account WHERE NOT suspended OR invitation IS NOT NULL)
        OR EXISTS (SELECT FROM staff_grant WHERE ended_at IS NULL)
        OR EXISTS (SELECT FROM vendor_grant WHERE ended_at IS NULL)
        OR EXISTS (SELECT FROM login_subject WHERE NOT recovery_hold)""").fetchone()[0]:
        raise AssertionError("Restored access was not quarantined")


def verify(restored,recovery,expected,workforce_before):
    # Use an independently supplied recovery keyring rather than process-global writer settings.
    from .addresses import unpack
    from psycopg.rows import dict_row
    with restored.cursor(row_factory=dict_row) as cur:
        cipher = cur.execute("SELECT * FROM quote_destination WHERE quote_id="
                             "(SELECT quote_id FROM purchase WHERE id=%s)",(expected[0][0],)).fetchone()
    from .checkout import Denied
    if workforce_snapshot(restored)!=workforce_before:
        raise AssertionError("Restore changed factors, counters, principal state or audit history")
    from . import workforce_factor
    keys = recovery["workforce_keys"]
    versions = set()
    for principal,blob,_ in workforce_before[0]:
        versions.add(blob.split(b":",3)[2])
        try:
            workforce_factor.open_secret(principal,blob,keys={})
        except Denied as error:
            if error.status!=503:
                raise
        else:
            raise AssertionError("Restored factor opened without key")
        workforce_factor.open_secret(principal,blob,keys=keys)
    if versions!={b"current",b"next"}:
        raise AssertionError("Missing historical or current factor key")
    if cipher:
        try:
            unpack(cipher,{})
        except Denied:
            pass
        else:
            raise AssertionError("Restored data opened without recovery keys")
    if not cipher or unpack(cipher,recovery)["address"]!="Fixture doorstep C":
        raise AssertionError("Restored checkout destination was not recoverable")
    if ledger(restored)!=expected:
        raise AssertionError("Restored seller, custody or cash ledger differs")


def facts(db):
    stock = db.execute("SELECT offer_id,units FROM partner_free_stock ORDER BY offer_id").fetchall()
    bill = db.execute("SELECT kind,qty,unit_paise FROM charge ORDER BY kind").fetchall()
    intake = db.execute("SELECT paused,version FROM intake_state").fetchall()
    if (not stock or sum(r[1] for r in stock)!=0 or intake!=[(True,1)]
            or bill!=[("fee",1,2000),("goods",1,7500)]):
        raise AssertionError("missing frozen bill, consumed stock or intake pause")
    receipts = db.execute("SELECT actor_id,client_key,response FROM command_result").fetchall()
    grants = db.execute("""SELECT has_table_privilege('ode_checkout','purchase','INSERT'),
            has_table_privilege('ode_checkout','customer_destination','SELECT'),
            has_table_privilege('ode_checkout','workforce_admin_event','INSERT'),
            has_table_privilege('ode_provision','purchase','INSERT')""").fetchone()
    return stock, bill, intake, receipts, grants


def replay(login):
    # Inside the fence: no restored login, listener, session or re-enabled grant.
    import django
    from django.conf import settings
    from django.db import connection, transaction
    from .local_owner import database
    from .checkout import submit
    config = database(login["port"],login["user"],login["password"]) | {"NAME":login["dbname"]}
    settings.configure(INSTALLED_APPS=["m1"],USE_TZ=True,DATABASES={"default":config})
    django.setup()
    try:
        with transaction.atomic(), connection.cursor() as cur:
            cur.execute("SET LOCAL ROLE ode_checkout")
            cur.execute("""SELECT actor_id,client_key,response,q.id,q.cart_version FROM command_result r
                JOIN purchase p ON p.id=r.order_id JOIN quote q ON q.id=p.quote_id""")
            (actor,key,response,quote,version), = cur.fetchall()
            result = submit(actor,key,{"quoteId":str(quote),"cartVersion":version,"method":"cod"},None)
            if result != (200,json.loads(response)):
                raise AssertionError("original receipt unavailable")
            transaction.set_rollback(True)
    finally:
        connection.close()


def roundtrip(login, recovery, snapshot, expected, workforce_before):
    import unittest
    check = unittest.TestCase()
    root = backup.ROOT/".tmp"
    vault = Path(tempfile.mkdtemp(dir=root,prefix="drill-vault-"))
    destination = Path(tempfile.mkdtemp(dir=root,prefix="drill-destination-"))
    cert, key = vault/"recipient.pem", vault/"private.pem"
    backup.command([backup.OPENSSL,"req","-x509","-newkey","rsa:3072","-nodes","-days","1",
                    "-subj","/CN=synthetic-recovery","-keyout",key,"-out",cert])
    backup.write_new(vault/"rings.json",json.dumps(recovery).encode())
    with backup.exclusive(destination), check.assertRaises(FileExistsError):
        backup.capture(destination,cert,login)
    point = backup.capture(destination,cert,login)
    marker = backup.latest(destination,120)
    digest = marker["sha256"]
    backup.write_new(vault/"digest",digest.encode())
    with check.assertRaises(ValueError):
        backup.latest(destination,0)
    with check.assertRaises(ValueError):
        backup.decrypt(point,vault/"missing",digest)
    with tempfile.TemporaryDirectory(dir=root) as tmp:
        other = Path(tmp)/"wrong.pem"
        backup.command([backup.OPENSSL,"genpkey","-algorithm","RSA","-out",other])
        with check.assertRaises(RuntimeError):
            backup.decrypt(point,other,digest)
        damaged = Path(tmp)/"point-000"
        damaged.mkdir()
        with check.assertRaises(ValueError):
            backup.latest(Path(tmp),120)
        shutil.copyfile(point/"complete.json",damaged/"complete.json")
        backup.write_new(damaged/"site.cms",(point/"site.cms").read_bytes()[:-10])
        with check.assertRaises(ValueError):
            backup.decrypt(damaged,key,digest)
        with check.assertRaises(RuntimeError):
            backup.capture(Path(tmp),vault/"missing",login)
        with check.assertRaisesRegex(ValueError,"failed or incomplete"):
            backup.latest(Path(tmp),120)
    # Recovery starts from an independent copy; no relative path into the writer.
    received = Path(tempfile.mkdtemp(dir=root,prefix="drill-transfer-"))/point.name
    shutil.copytree(point,received)
    age = time.time()-marker["start"]
    start = time.monotonic()
    with backup.empty_cluster() as restored_login:
        archive = backup.decrypt(received,key,(vault/"digest").read_text())
        with psycopg.connect(**restored_login) as db:
            db.execute("CREATE ROLE ode_checkout")
        with check.assertRaises(RuntimeError):
            backup.load_empty(restored_login,archive,received)
        with psycopg.connect(**restored_login) as db:
            db.execute("CREATE ROLE ode_provision")
        backup.load_empty(restored_login,archive,received)
        with check.assertRaises(ValueError):
            backup.load_empty(restored_login,archive,received)
        with psycopg.connect(**restored_login) as db:
            with db.transaction(force_rollback=True), check.assertRaises(ValueError):
                db.execute("DELETE FROM django_migrations WHERE name=(SELECT max(name) FROM django_migrations)")
                backup.schema(db)
            backup.schema(db)
            if db.execute("""SELECT bool_or(rolcanlogin OR has_database_privilege(rolname,current_database(),'CONNECT'))
                    FROM pg_roles WHERE rolname IN ('ode_checkout','ode_provision')""").fetchone() != (False,):
                raise AssertionError("database not fenced")
            check.assertEqual(facts(db),snapshot)
            check.assertEqual(snapshot[-1],(True,False,False,False))
            quarantine(db)
            verify(db,json.loads((vault/"rings.json").read_bytes()),expected,workforce_before)
        replay(restored_login)
        with psycopg.connect(**restored_login) as db:
            check.assertEqual(facts(db),snapshot)
            check.assertEqual(ledger(db),expected)
        seconds = time.monotonic()-start
    print("PASS CMS authenticated decryption; fenced NOLOGIN/CONNECT, role/schema, overlap, failed, stale, "
          "missing/wrong key, corrupt/incomplete, overwrite rejected; 0 free, 7500+2000, pause v1, receipt 200")
    return received, seconds, age
