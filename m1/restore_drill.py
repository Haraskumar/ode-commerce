"""Called only by the fresh-cluster runner; no source/destination URL or restore-in-place mode."""
from pathlib import Path
import subprocess
import tempfile

import psycopg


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


def run(pg, folder, port, password, env, recovery):
    login = dict(host="127.0.0.1",port=port,user="ode_fixture",password=password)
    source, target = "ode_m1_test", "ode_restore_check"
    with psycopg.connect(**login,dbname="postgres",autocommit=True) as admin:
        if Path(admin.execute("SHOW data_directory").fetchone()[0]).resolve() != (folder/"data").resolve():
            raise RuntimeError("Not the runner's disposable cluster")
        # Refuse an existing target; no DROP, clean or overwrite operation.
        admin.execute("CREATE DATABASE ode_restore_check ALLOW_CONNECTIONS false")
        admin.execute("REVOKE CONNECT ON DATABASE ode_restore_check FROM PUBLIC, ode_checkout, ode_provision")
        admin.execute("ALTER DATABASE ode_restore_check ALLOW_CONNECTIONS true")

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

    # Use only this fixture's generated libpq credentials. Never echo or pass them on argv.
    pg_env = {k:v for k,v in env.items() if not k.upper().startswith(("PG","ODE_"))}
    pg_env.update(PGHOST="127.0.0.1",PGPORT=str(port),PGUSER="ode_fixture",PGPASSWORD=password)
    with tempfile.TemporaryFile(dir=folder) as archive:
        subprocess.run([pg/"pg_dump.exe","--no-password","--format=custom",
                        "--exclude-table-data=public.customer_session",
                        "--exclude-table-data=public.workforce_session",source],
                       env=pg_env,stdout=archive,check=True)
        archive.seek(0)
        subprocess.run([pg/"pg_restore.exe","--no-password","--single-transaction","--exit-on-error",
                        "--dbname",target],env=pg_env,stdin=archive,check=True)

    with psycopg.connect(**login,dbname=target) as restored:
        if restored.execute("""SELECT has_database_privilege('ode_checkout',current_database(),'CONNECT')
            OR has_database_privilege('ode_provision',current_database(),'CONNECT')""").fetchone()[0]:
            raise AssertionError("Restored database is not fenced")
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
    print("PASS fenced logical restore: same order, seller and COD receipts; 9500 collected, "
          "9000 acknowledged, 500 outstanding. Both workforce keys and audit preserved; "
          "no restored sessions, usable invitations, active accounts or live grants.")
