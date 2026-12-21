"""Explicit synthetic-only owner console. No web application or fixture settings."""
import argparse
from getpass import GetPassWarning, getpass
import json
import os
from pathlib import Path
import re
import shlex
import sys
from uuid import UUID
import warnings

import django
from django.conf import settings
from django.core.management import call_command
from django.db import DatabaseError, connections, transaction
import psycopg
from psycopg import sql

from . import workforce, workforce_admin, workforce_factor
from .checkout import Denied
from .db_grants import owner_grants, runtime_grants

DATA = Path(__file__).resolve().parents[1] / ".ode-local" / "data"
DATABASE = "ode_owner_local"
ADMIN = "ode_local_admin"


def local_port() -> int:
    # No supplied URL, libpq redirect, fallback to a default port or arbitrary data path.
    if (os.environ.get("ODE_LOCAL_MODE") != "synthetic-owner"
            or any(k.upper().startswith(("PG", "ODE_M1_", "ODE_WORKFORCE_", "ODE_BROWSER_"))
                   for k in os.environ) or "DJANGO_SETTINGS_MODULE" in os.environ):
        raise ValueError("wrong environment")
    pid = (DATA / "postmaster.pid").read_text(encoding="utf-8").splitlines()
    if (len(pid) < 8 or Path(pid[1]).resolve() != DATA.resolve()
            or pid[5] != "127.0.0.1" or pid[7].strip() != "ready"):
        raise ValueError("wrong cluster")
    port = int(pid[3])
    if not 1024 <= port <= 65535:
        raise ValueError("invalid local port")
    return port


def database(port: int, user: str, password: str) -> dict:
    if not password:
        raise ValueError("missing password")
    return {"ENGINE": "django.db.backends.postgresql", "NAME": DATABASE, "USER": user,
            "PASSWORD": password, "HOST": "127.0.0.1", "PORT": port,
            "OPTIONS": {"connect_timeout": 3, "options": "-c lock_timeout=5000"}}


def migrate(port: int) -> None:
    password = getpass("Dedicated cluster administrator password: ")
    config = database(port, ADMIN, password)
    with psycopg.connect(host=config["HOST"], port=port, user=ADMIN, password=password,
                         dbname="postgres", autocommit=True, connect_timeout=3) as db:
        if Path(db.execute("SHOW data_directory").fetchone()[0]).resolve() != DATA.resolve():
            raise ValueError("unexpected cluster")
        if not db.execute("SELECT 1 FROM pg_database WHERE datname=%s", (DATABASE,)).fetchone():
            db.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(DATABASE)))
        with db.transaction():
            if not db.execute("SELECT 1 FROM pg_roles WHERE rolname='ode_provision'").fetchone():
                secret = getpass("New, separate provisioning password: ")
                if len(secret) < 32 or secret == password:
                    raise ValueError("invalid provisioning password")
                verifier = db.pgconn.encrypt_password(secret.encode(), b"ode_provision", b"scram-sha-256")
                db.execute(sql.SQL("CREATE ROLE ode_provision LOGIN PASSWORD {}").format(
                    sql.Literal(verifier.decode())))
            db.execute("""DO $$BEGIN
                IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='ode_checkout') THEN
                    CREATE ROLE ode_checkout NOLOGIN;
                END IF;
                IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname='ode_operator') THEN
                    CREATE ROLE ode_operator NOLOGIN IN ROLE ode_checkout;
                END IF;
            END$$""")
            db.execute("REVOKE CONNECT ON DATABASE ode_owner_local FROM PUBLIC")
            db.execute("GRANT CONNECT ON DATABASE ode_owner_local TO ode_provision")
    settings.configure(INSTALLED_APPS=["m1"], DATABASES={"default": config}, USE_TZ=True)
    django.setup()
    call_command("migrate", interactive=False, verbosity=0)
    with transaction.atomic(), connections["default"].cursor() as cur:
        runtime_grants(cur, workforce=True, combined=True)
        owner_grants(cur)
    print("Migrated dedicated local database; owner console grants installed.")


def configure_console(port: int) -> None:
    site = UUID(os.environ["ODE_LOCAL_SITE"])
    config = database(port, "ode_provision", getpass("Provisioning password: "))
    django_key = getpass("Local Django secret (64 hex): ")
    key = getpass("Retained local factor encryption key (64 hex): ")
    if (not all(re.fullmatch("[0-9a-fA-F]{64}", k) for k in (django_key, key))
            or key.lower() == django_key.lower()):
        raise ValueError("invalid keys")
    configure_provision(site, config, django_key, key)


def configure_provision(site: UUID, config: dict, django_key: str, key: str) -> None:
    settings.configure(
        SECRET_KEY=django_key, INSTALLED_APPS=["m1"], USE_TZ=True, TIME_ZONE="Asia/Kolkata",
        DATABASES={"default": {}, "provision": config}, ODE_OWNER_SITE=site, ODE_LOCAL_OWNER=True,
        ODE_DISPOSABLE=False, ODE_BROWSER_DEMO=False, WORKFORCE_WEB=False,
        M1_ALLOW_SYNTHETIC_ACTOR=False, M2_ALLOW_SYNTHETIC_STAFF=False, CUSTOMER_AUTH_MODE="disabled",
        WORKFORCE_ACTIVE="local", WORKFORCE_KEYS=json.dumps({"local": key}), WORKFORCE_FACTOR_KEY=None,
        WORKFORCE_INVITE=1800, WORKFORCE_WINDOW=300, WORKFORCE_ACCOUNT_LIMIT=10,
        WORKFORCE_PEER_LIMIT=80, WORKFORCE_GLOBAL_LIMIT=300,
    )
    django.setup()
    with connections["provision"].cursor() as cur:
        cur.execute("""SELECT principal_id,factor FROM workforce_account
                       WHERE is_owner AND factor IS NOT NULL""")
        existing = cur.fetchone()
        if existing:
            # Don't seal new accounts under an accidentally changed key.
            workforce_factor.open_secret(*existing)


def enrol(login: str, invitation: str, password: str, seed: str, code: str) -> UUID:
    """Private, atomic invitation activation and TOTP confirmation. No issued session."""
    workforce_admin.require_console()
    if not getattr(settings, "ODE_LOCAL_OWNER", False):
        raise Denied(403, "provisioning_unavailable")
    login = workforce.login_name(login)
    workforce.throttle("enrol", login, using="provision")
    if not re.fullmatch("[A-Z2-7]{32}", seed):
        raise ValueError("invalid setup key")
    with transaction.atomic(using="provision"), connections["provision"].cursor() as cur:
        principal = workforce.activate(cur, login, invitation, password)
        sealed = workforce_factor.seal(principal, seed)
        step = workforce_factor.verify(principal, sealed, code, None)
        cur.execute("SELECT ode_setup.confirm_initial(%s,%s,%s)", (principal, sealed, step))
        return principal


def execute(line: str):
    """No command accepts a credential as an argument."""
    from . import provision
    parts = shlex.split(line)
    if not parts:
        raise ValueError
    action, *args = parts
    if action == "enrol" and len(args) == 1:
        return enrol(args[0], getpass("Invitation: "), getpass("New password: "),
                     getpass("New authenticator setup key: "), getpass("Current authenticator code: "))
    if action in workforce_admin.COMMANDS:
        if len(args) != (3 if action in ("grant", "revoke") else 1):
            raise ValueError
        invitation = getpass("New single-use invitation: ") if action in ("bootstrap", "create", "reinvite") else None
        if action == "bootstrap":
            return workforce_admin.bootstrap(args[0], invitation)
        login, *grant = args
        return workforce_admin.manage(*credentials(), action, login, invitation=invitation,
                                      role=grant[0] if grant else None, scope=UUID(grant[1]) if grant else None)
    if action == "intake":
        from .intake import owner
        return owner(credentials(), args)
    if action == "import":
        from . import catalogue_import
        if len(args) not in (3, 4, 5):
            raise ValueError
        seller, file_path, mode = UUID(args[0]), Path(args[1]), args[2]
        update_master, expected_master_hash = False, None
        if len(args) >= 4:
            if args[3] != "--update-master":
                raise ValueError
            update_master = True
        if len(args) == 5:
            expected_master_hash = args[4]
        if mode == "dry-run":
            if expected_master_hash is not None:
                raise ValueError
            return catalogue_import.dry_run_import(seller, file_path, update_master=update_master)
        if mode == "apply":
            return catalogue_import.apply_import(*credentials(), seller, file_path,
                                                 update_master=update_master,
                                                 expected_master_hash=expected_master_hash)
        raise ValueError
    command = provision.parse(action, args)
    return provision.run(*credentials(), command)


def credentials() -> tuple[str, str, str]:
    return input("Owner login: "), getpass("Owner password: "), getpass("Fresh owner factor code: ")


def console() -> None:
    print("Synthetic owner console. Selected site:", settings.ODE_OWNER_SITE)
    print("bootstrap/enrol/create/reinvite/status/suspend/hold-factor/hold-password LOGIN | "
          "grant/revoke LOGIN ROLE UUID | area | slot | shop | sku | sku-code | "
          "sku-meta-preview CODE NAME_EN NAME_GU NAME_HI BRAND CATEGORY ALIASES | "
          "sku-meta CODE ... HASH | offer | offer-code | stock | stock-add OFFER DELTA REF | "
          "stock-free OFFER UNALLOCATED CEILING|none COMMITTED [REF] | "
          "import SELLER FILE dry-run|apply [--update-master [HASH]] | intake status | intake pause/resume VERSION REASON | show | quit")
    while True:
        line = input("owner> ").strip()
        if line == "quit":
            return
        try:
            print(json.dumps(execute(line), default=str, ensure_ascii=False))
        except Denied as exc:
            if hasattr(exc, "summary") and exc.summary:
                print(json.dumps(exc.summary, indent=2, ensure_ascii=False))
            elif len(exc.body) > 1:
                print(json.dumps(exc.body, indent=2, ensure_ascii=False))
            else:
                print("Denied:", exc.body["error"])
        except ValueError:
            print("Invalid arguments or values. Check the local owner runbook.")
        except DatabaseError:
            print("Database rejected command. Check existing IDs, grants and current state.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=("migrate", "console"))
    args = parser.parse_args()
    if not sys.stdin.isatty():
        raise SystemExit("A private interactive terminal is required.")
    warnings.simplefilter("error", GetPassWarning)
    try:
        port = local_port()
        if args.operation == "migrate":
            migrate(port)
        else:
            configure_console(port)
            console()
    except (KeyError, ValueError, OSError, Denied, DatabaseError, psycopg.Error, GetPassWarning, EOFError):
        raise SystemExit("Check dedicated cluster, local mode, selected site and private inputs.") from None
    finally:
        if settings.configured:
            connections.close_all()


if __name__ == "__main__":
    main()
