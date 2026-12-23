"""Private, loopback-only staging workers. No initializer, test identity or owner login."""
import argparse
import base64
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit
from uuid import UUID

import django
from django.conf import settings
from django.core import checks
from django.db import connection, transaction

from . import address_crypto, limits, workforce_factor
from .local_owner import database
from .rehearsal import check_database
from .web_config import WEB_SETTINGS, WORKFORCE_SETTINGS

DB = "ode_private"
ROLES = {"customer":"ode_checkout", "staff":"ode_operator"}


def origin_host(origin: str) -> str:
    parsed = urlsplit(origin)
    host = parsed.hostname or ""
    if (not re.fullmatch(r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}", host)
            or parsed.port is None or not safe_port(parsed.port) or origin != f"https://{host}:{parsed.port}"):
        raise ValueError("invalid private origin")
    return host


def safe_port(port: int) -> bool:
    return type(port) is int and 1024 <= port <= 65535 and port not in (8765,8766)


def unique(pairs):
    result = dict(pairs)
    if len(pairs) != len(result):
        raise ValueError("duplicate setting")
    return result


def options(config: dict, portal: str) -> dict:
    staff = portal == "staff"
    role = ROLES[portal]
    fields = {"profile","database","dbPort","role","dbPassword","site","instance","provider",
              "customer","staff","upstream","guard","django","proof","addressActive","addressKeys"}
    if staff:
        fields.update(("factorActive","factorKeys"))
    if (set(config) != fields or config["profile"] != "private-staging" or config["database"] != DB
            or config["role"] != role or config["provider"] != "disabled"):
        raise ValueError("profile, role or provider mismatch")
    hosts = [origin_host(config[name]) for name in ROLES]
    ports = [urlsplit(config[name]).port for name in ROLES]+[config["upstream"],config["dbPort"]]
    if len(set(hosts)) != 2 or len(set(ports)) != 4 or not all(map(safe_port, ports)):
        raise ValueError("origins and ports must be separate")

    ring = config.get("factorKeys", {})
    if staff and config["factorActive"] not in ring:
        raise ValueError("missing active factor key")
    keys = [config[name] for name in ("django","proof","guard")] + list(ring.values())
    if (not all(re.fullmatch("[a-f0-9]{64}", key) for key in keys)
            or not all(workforce_factor.KID.fullmatch(k) for k in ring)):
        raise ValueError("invalid keyring")
    material = [bytes.fromhex(key) for key in keys]
    address = {"ODE_ADDRESS_PROFILE":"staging","ODE_ADDRESS_STAGING_ACTIVE":config["addressActive"],
               "ODE_ADDRESS_STAGING_KEYS":json.dumps(config["addressKeys"])}
    _, active, address_keys = address_crypto.config(address)
    if active not in address_keys:
        raise ValueError("missing active address key")
    for kid, key in address_keys.items():
        address_crypto.cipher_for(address_keys,kid,bytes(12),b"preflight")
        material.append(base64.b64decode(key,validate=True))
    password = config["dbPassword"]
    if (not isinstance(password,str) or len(password)<32 or len(set(password))<12
            or password in keys or password in address_keys.values()
            or any(len(set(key)) < 16 for key in material) or len(set(material)) != len(material)):
        raise ValueError("weak or reused secret")
    db = database(config["dbPort"], role, password) | {"NAME":DB}
    db["OPTIONS"]["options"] += " -c statement_timeout=8000"
    web = WORKFORCE_SETTINGS if staff else WEB_SETTINGS
    common = {k:v for k,v in vars(limits).items() if k.isupper()}
    return common | web | dict(
        INSTALLED_APPS=["m1"], USE_TZ=True, TIME_ZONE="Asia/Kolkata", DEBUG=False,
        DATABASES={"default":db}, SECRET_KEY=config["django"], DELIVERY_SECRET=config["proof"],
        ODE_PRIVATE=True, ODE_DISPOSABLE=False, ODE_BROWSER_DEMO=False, ODE_DISPLAY_TEST_CODE=False,
        ODE_SHIFT_INSTANCE=UUID(config["instance"]), ODE_DEMO_SITE=UUID(config["site"]),
        ODE_ORIGIN=config[portal], ALLOWED_HOSTS=[origin_host(config[portal])],
        M1_ALLOW_SYNTHETIC_ACTOR=False, M2_ALLOW_SYNTHETIC_STAFF=False,
        WORKFORCE_WEB=staff, WORKFORCE_FACTOR_KEY=None, WORKFORCE_ACTIVE=config.get("factorActive"),
        WORKFORCE_KEYS=json.dumps(ring) if staff else None, CUSTOMER_AUTH_MODE="disabled",
        LOCAL_LOGIN_KEY=None, SESSION_COOKIE_SECURE=True, SECURE_SSL_REDIRECT=True,
        SECURE_HSTS_SECONDS=3600, SECURE_HSTS_INCLUDE_SUBDOMAINS=False, SECURE_HSTS_PRELOAD=False,
        MIDDLEWARE=[web["MIDDLEWARE"][0], "django.middleware.security.SecurityMiddleware",
                    "django.middleware.clickjacking.XFrameOptionsMiddleware", *web["MIDDLEWARE"][1:]],
        ODE_ADDRESS_ENV=address)


def check_site():
    with transaction.atomic(), connection.cursor() as cur:
        cur.execute("SET LOCAL statement_timeout='1000ms'")
        role = connection.settings_dict["USER"]
        check_database(cur, settings.ODE_SHIFT_INSTANCE, settings.ODE_DEMO_SITE, role, database=DB)
        cur.execute("""SELECT session_user=current_user AND NOT rolreplication AND NOT rolbypassrls
            AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member=r.oid)
            AND NOT EXISTS (SELECT FROM pg_class WHERE relowner=r.oid)
            AND NOT has_database_privilege(current_database(),'CREATE')
            AND NOT has_schema_privilege('public','CREATE') AND NOT has_schema_privilege('ode_setup','USAGE')
            AND NOT has_table_privilege('workforce_admin_event','INSERT')
            AND NOT has_table_privilege('vendor_grant','SELECT')
            AND NOT has_table_privilege('customer_destination','SELECT')
            FROM pg_roles r WHERE rolname=current_user""")
        if cur.fetchone() != (True,):
            raise ValueError("privileged web role")
        cur.execute("""SELECT has_table_privilege('workforce_account','SELECT'),
            has_any_column_privilege('workforce_session','UPDATE'),
            has_table_privilege('workforce_budget','INSERT'),
            has_table_privilege('shop_shortage','INSERT'), has_table_privilege('followup_review','INSERT'),
            has_function_privilege('workforce_enabled(uuid)','EXECUTE'),
            has_table_privilege('customer_session','SELECT')""")
        staff = role == "ode_operator"
        if cur.fetchone() != (staff,)*6 + (not staff,):
            raise ValueError("wrong grants")
        cur.execute("SELECT site_id FROM intake_state")
        if cur.fetchall() != [(settings.ODE_DEMO_SITE,)]:
            raise ValueError("intake unavailable")
        cur.execute("SELECT order_id FROM shortage_hold LIMIT 0")


def configure(portal: str):
    if any(k.startswith(("ODE_", "PG", "DJANGO_")) or k == "DATABASE_URL" for k in os.environ):
        raise ValueError("unexpected ambient settings")
    path = Path(os.environ["PRIVATE_CONFIG"])
    if not path.is_absolute():
        raise ValueError("absolute config required")
    config = json.loads(path.read_text(encoding="utf8"), object_pairs_hook=unique)
    settings.configure(**options(config, portal))
    os.environ.update(settings.ODE_ADDRESS_ENV)
    django.setup()
    if (settings.DEBUG or settings.CSRF_TRUSTED_ORIGINS or settings.CSRF_COOKIE_DOMAIN
            or not settings.CSRF_COOKIE_SECURE or not settings.CSRF_COOKIE_HTTPONLY
            or not settings.SESSION_COOKIE_SECURE or settings.SECURE_PROXY_SSL_HEADER
            or settings.M1_ALLOW_SYNTHETIC_ACTOR or settings.M2_ALLOW_SYNTHETIC_STAFF):
        raise ValueError("unsafe transport")
    for issue in checks.run_checks(include_deployment_checks=True):
        print("Django deploy:", issue.id, file=sys.stderr, flush=True)
        # Host-only HSTS: no authority over sibling hosts or browser preload lists.
        if issue.id not in {"security.W005","security.W021"}:
            raise ValueError("deployment check failed")
    check_site()
    if settings.WORKFORCE_WEB:
        with connection.cursor() as cur:
            cur.execute("SELECT principal_id,factor FROM workforce_account WHERE factor IS NOT NULL")
            for principal, blob in cur:
                workforce_factor.open_secret(principal,blob)
    connection.close()
    return config


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("preflight","serve"))
    parser.add_argument("portal", choices=ROLES)
    args = parser.parse_args()
    try:
        config = configure(args.portal)
        print("Validated private configuration, Django deploy checks, role and schema.", file=sys.stderr, flush=True)
        if args.portal == "customer":
            print("NOT READY: customer OTP provider disabled; no login, verification or checkout.", file=sys.stderr)
            if args.action == "preflight":
                return 2
        if args.action == "serve":
            from django.core.wsgi import get_wsgi_application
            from .upstream import serve
            serve(get_wsgi_application(), config["upstream"], config["guard"])
        return 0
    except Exception as exc:
        print(f"Private worker refused ({type(exc).__name__}); check settings, keys, role and schema.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
