"""Windows M1 runner: always initialize a new cluster, never adopt an existing DB."""
import argparse
import base64
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile

import psycopg
from psycopg import sql

ROOT = Path(__file__).resolve().parents[1]
PG = ROOT / ".tmp/m1-tools/pgsql/bin"


def workforce_grants(db, role):
    # The separate provisioning login is never supplied to an HTTPS server.
    db.execute(sql.SQL("""GRANT USAGE ON SCHEMA public TO ode_provision;
        GRANT SELECT ON principal,site,zone,seller,staff_grant,vendor_grant TO ode_provision;
        GRANT INSERT(enabled) ON principal TO ode_provision;
        GRANT INSERT, UPDATE(ended_at) ON staff_grant,vendor_grant TO ode_provision;
        GRANT INSERT, UPDATE(invitation,invite_until,password_hash,suspended) ON workforce_account TO ode_provision;
        GRANT INSERT ON workforce_admin_event TO ode_provision;
        GRANT SELECT, INSERT ON workforce_recovery TO ode_provision;
        GRANT SELECT ON workforce_account,workforce_budget TO ode_provision;
        GRANT UPDATE(last_step) ON workforce_account TO {role},ode_provision;
        GRANT EXECUTE ON FUNCTION workforce_enabled(uuid) TO {role},ode_provision;
        GRANT INSERT, UPDATE(started_at,attempts) ON workforce_budget TO {role},ode_provision;
        GRANT UPDATE(password_hash,invitation,invite_until,factor) ON workforce_account TO {role};
        GRANT INSERT, UPDATE(seen_at,revoked_at,pending_factor,pending_until)
            ON workforce_session TO {role};
        GRANT INSERT ON workforce_security_event TO {role}""").format(role=sql.Identifier(role)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("test", "demo", "packing-demo", "delivery-demo", "delivery-upgrade",
                                          "vendor-demo", "partner-demo", "direct-demo", "restore-drill", "browser", "browser-smoke", "two-vendor-smoke",
                                          "workforce","workforce-smoke","operator-smoke"))
    parser.add_argument("--match", help="unittest -k pattern for a focused test run")
    args = parser.parse_args()
    if subprocess.check_output([PG / "postgres.exe", "--version"], text=True).strip() != "postgres (PostgreSQL) 17.12":
        raise SystemExit("Expected the pinned PostgreSQL 17.12 Windows binaries")
    base = ROOT / ".tmp/m1-clusters"
    base.mkdir(parents=True, exist_ok=True)
    folder = Path(tempfile.mkdtemp(dir=base))
    data = folder / "data"
    admin = secrets.token_urlsafe(32)
    runtime = secrets.token_urlsafe(32)
    # Do not inherit ambient libpq service files, credentials or connection overrides.
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("PG","ODE_ADDRESS_","ODE_WORKFORCE_"))}
    workforce = args.action in ("test","workforce","workforce-smoke","operator-smoke","restore-drill")
    combined = args.action in ("workforce","operator-smoke")
    if combined:
        operator = secrets.token_urlsafe(32)
    if workforce:
        provision = secrets.token_urlsafe(32)
        workforce_keys = {"current":secrets.token_hex(32)}
        env.update(ODE_WORKFORCE_ACTIVE="current",ODE_WORKFORCE_KEYS=json.dumps(workforce_keys))
    ephemeral = base64.b64encode(secrets.token_bytes(32)).decode()
    env.update(ODE_ADDRESS_PROFILE="synthetic",ODE_ADDRESS_SYNTHETIC_ACTIVE="run",
               ODE_ADDRESS_SYNTHETIC_KEYS=json.dumps({"run":ephemeral}))
    # Independent recovery configuration: a new active key plus the retained decrypt key.
    recovery = {"ODE_ADDRESS_PROFILE":"synthetic","ODE_M1_SYNTHETIC":"disposable",
                "ODE_ADDRESS_SYNTHETIC_ACTIVE":"recovery","ODE_ADDRESS_SYNTHETIC_KEYS":
                json.dumps({"run":ephemeral,"recovery":base64.b64encode(secrets.token_bytes(32)).decode()})}
    pwfile = folder / "init-password"
    pwfile.write_text(admin, encoding="ascii")
    try:
        subprocess.run([PG / "initdb.exe", "-D", data, "-U", "ode_fixture",
                        "-A", "scram-sha-256", "--pwfile", pwfile, "--locale=C",
                        "--encoding=UTF8"], check=True, env=env)
    finally:
        pwfile.unlink(missing_ok=True)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    ctl = [str(PG / "pg_ctl.exe"), "-D", str(data)]
    subprocess.run([*ctl, "-w", "-l", str(folder / "server.log"), "-o",
                    f"-h 127.0.0.1 -p {port}", "start"], check=True, env=env)
    try:
        # Authenticate with a per-run random secret; verify data_directory before writes.
        with psycopg.connect(host="127.0.0.1", port=port, user="ode_fixture", password=admin,
                             dbname="postgres", autocommit=True) as db:
            if Path(db.execute("SHOW data_directory").fetchone()[0]).resolve() != data.resolve():
                raise RuntimeError("Unexpected database directory")
            db.execute("CREATE DATABASE ode_m1_test")
            db.execute(sql.SQL("CREATE ROLE ode_checkout LOGIN PASSWORD {}").format(sql.Literal(runtime)))
            if combined:
                db.execute(sql.SQL("CREATE ROLE ode_operator LOGIN PASSWORD {} IN ROLE ode_checkout").format(sql.Literal(operator)))
            if workforce:
                db.execute(sql.SQL("CREATE ROLE ode_provision LOGIN PASSWORD {}").format(sql.Literal(provision)))
        env.update(ODE_M1_ROLE="ode_fixture", ODE_M1_PASSWORD=admin, ODE_M1_PORT=str(port),
                   DJANGO_SETTINGS_MODULE="m1.settings")
        migrate = [sys.executable, "-m", "django", "migrate", "--noinput"]
        if args.action == "delivery-upgrade":
            env.update(ODE_M1_FIXTURE_PASSWORD=admin, ODE_M1_SYNTHETIC="disposable",
                       ODE_M1_AUTH_MODE="local_test", ODE_M1_AUTH_KEY=secrets.token_hex(32),
                       ODE_M2_STAFF="fixture")
            subprocess.run([sys.executable,"-m","m1.delivery_upgrade"], cwd=ROOT,env=env,check=True)
            return
        for _ in range(2):
            subprocess.run(migrate, cwd=ROOT, env=env, check=True)
        with psycopg.connect(host="127.0.0.1", port=port, user="ode_fixture", password=admin,
                             dbname="ode_m1_test") as db:
            db.execute("GRANT USAGE ON SCHEMA public TO ode_checkout")
            db.execute("GRANT SELECT ON ALL TABLES IN SCHEMA public TO ode_checkout")
            db.execute("REVOKE SELECT ON delivery_stop,customer_destination,quote_destination FROM ode_checkout")
            db.execute("REVOKE SELECT ON workforce_security_event,workforce_admin_event,workforce_recovery FROM ode_checkout")
            if combined:
                db.execute("REVOKE SELECT ON workforce_account,workforce_session,workforce_budget FROM ode_checkout")
                db.execute("GRANT SELECT ON workforce_account,workforce_session,workforce_budget TO ode_operator")
            if workforce:
                workforce_grants(db,"ode_operator" if combined else "ode_checkout")
                env["ODE_WORKFORCE_ADMIN_PASSWORD"] = provision
            else:
                db.execute("REVOKE SELECT ON workforce_account,workforce_session,workforce_budget FROM ode_checkout")
            db.execute("""GRANT EXECUTE ON FUNCTION m5_my_destinations(uuid,uuid,uuid),
                m5_write_destination(uuid,uuid,integer,uuid,text,boolean,bytea),
                m5_has_destination(uuid,uuid),m5_remove_destination(uuid,uuid,integer),
                m6_owner_stop(uuid,uuid),m6_rider_destination(uuid,uuid) TO ode_checkout""")
            db.execute("""GRANT EXECUTE ON FUNCTION m1_checkout_customer(uuid),
                          m1_checkout_slot(uuid,uuid), m1_checkout_items(uuid) TO ode_checkout""")
            db.execute("GRANT INSERT (customer_id, site_id, version), UPDATE (consumed, version) ON cart TO ode_checkout")
            db.execute("""GRANT INSERT, DELETE, UPDATE (qty, seen_unit_paise, seen_eligible)
                          ON cart_item TO ode_checkout""")
            db.execute("GRANT INSERT ON quote TO ode_checkout")
            db.execute("GRANT INSERT(enabled) ON principal TO ode_checkout")
            db.execute("GRANT INSERT(principal_id) ON customer TO ode_checkout")
            db.execute("GRANT EXECUTE ON FUNCTION m1_session_parent(text) TO ode_checkout")
            db.execute("""GRANT INSERT(phone_lookup,challenge_id,verifier,expires_at),
                          UPDATE(customer_id,challenge_id,verifier,expires_at,failures,failure_window)
                          ON login_subject TO ode_checkout""")
            db.execute("GRANT INSERT, UPDATE(window_start,sends) ON login_budget TO ode_checkout")
            db.execute("GRANT INSERT, UPDATE(revoked_at) ON customer_session TO ode_checkout")
            db.execute("GRANT UPDATE (booked) ON slot TO ode_checkout")
            db.execute("GRANT UPDATE (held) ON lot TO ode_checkout")
            db.execute("GRANT INSERT ON purchase, seller_group, order_line, revision, charge, reservation, tender, allocation, command_result TO ode_checkout")
            db.execute("GRANT EXECUTE ON FUNCTION m2_live_grants(uuid,text),m2_settle_holds(uuid,boolean,uuid,timestamptz) TO ode_checkout")
            db.execute("GRANT UPDATE(state,fulfilment_version) ON purchase TO ode_checkout")
            db.execute("GRANT UPDATE(disposition,bin_ref) ON reservation TO ode_checkout")
            db.execute("GRANT UPDATE(state) ON tender TO ode_checkout")
            db.execute("GRANT INSERT, UPDATE(packer_id,phase,hold_reason,checked_at,checked_by,checklist) ON packing TO ode_checkout")
            db.execute("GRANT INSERT ON packing_event TO ode_checkout")
            db.execute("REVOKE SELECT ON vendor_grant FROM ode_checkout")
            db.execute("GRANT EXECUTE ON FUNCTION m4_vendor_scope(uuid),m4_lock_vendor_offer(uuid,uuid) TO ode_checkout")
            db.execute("GRANT INSERT ON vendor_availability_event,partner_request,partner_decision,shop_ready,shop_release TO ode_checkout")
            db.execute("GRANT EXECUTE ON FUNCTION m4_service_terms(uuid,uuid),m4_decision_offer(uuid,uuid) TO ode_checkout")
            db.execute("""GRANT INSERT, UPDATE(rider_id,holder_id,phase,delivered_at,proof_id,proof_nonce,
                       proof_expires,window_start,wrong_attempts,issues,pickup_manifest) ON delivery_task TO ode_checkout""")
            db.execute("GRANT INSERT ON cod_collection,cash_ack,delivery_event TO ode_checkout")
        env.update(ODE_M1_ROLE="ode_checkout", ODE_M1_PASSWORD=runtime, ODE_M1_FIXTURE_PASSWORD=admin,
                   ODE_M1_SYNTHETIC="disposable", ODE_M1_AUTH_MODE="local_test",
                   ODE_M1_AUTH_KEY=secrets.token_hex(32))
        if combined:
            env.update(ODE_M1_ROLE="ode_operator",ODE_M1_PASSWORD=operator,ODE_WORKFORCE_CUSTOMER_PASSWORD=runtime)
        env["ODE_M2_STAFF"] = "fixture" if args.action in ("test","packing-demo","delivery-demo","vendor-demo","partner-demo","direct-demo","restore-drill") else "disabled"
        cmd = ["unittest", "-v", "m1.tests", "m1.test_shopping", "m1.test_identity", "m1.test_web",
               "m1.test_packing", "m1.test_delivery", "m1.test_vendor", "m1.test_partner",
               "m1.test_direct", "m1.test_addresses","m1.test_batch","m1.test_workforce"] if args.action == "test" else ["m1.fixture"]
        if args.action in ("direct-demo","restore-drill"):
            cmd = ["m1.direct_fixture"]
        if args.action == "partner-demo":
            cmd = ["m1.partner_fixture"]
        if args.action == "vendor-demo":
            cmd = ["m1.vendor_fixture"]
        if args.action == "delivery-demo":
            cmd = ["m1.delivery_fixture"]
        if args.action == "packing-demo":
            cmd = ["m1.packing_fixture"]
        if args.action in ("browser", "browser-smoke", "two-vendor-smoke"):
            env.update(ODE_BROWSER_MODE="loopback_tls", ODE_DISPLAY_TEST_CODE="fictional_only")
            cmd = ["m1.browser_demo"]
            if args.action != "browser":
                cmd.append("--smoke")
            if args.action == "two-vendor-smoke":
                cmd.append("--two-shops")
        if args.action == "test" and args.match:
            cmd.extend(["-k", args.match])
        if args.action in ("workforce","workforce-smoke","operator-smoke"):
            cmd = ["m1.workforce_demo",args.action]
        subprocess.run([sys.executable, "-m", *cmd], cwd=ROOT, env=env, check=True)
        if args.action == "restore-drill":
            recovery["workforce_keys"] = workforce_keys | {"next":secrets.token_hex(32)}
            env["ODE_WORKFORCE_KEYS"] = json.dumps(recovery["workforce_keys"])
            subprocess.run([sys.executable,"-m","m1.recovery_fixture"],cwd=ROOT,env=env,check=True)
            from .restore_drill import run
            run(PG, folder, port, admin, env, recovery)
    finally:
        subprocess.run([*ctl, "-m", "fast", "-w", "stop"], env=env, check=True)
        print(f"Stopped disposable cluster: {folder}")


if __name__ == "__main__":
    main()
