"""Invoked only by sandbox on its fresh, migrated template, never from the web."""
import base64
import json
from contextlib import ExitStack
from http.client import HTTPSConnection
import socket
import ssl
import time
from urllib.parse import urlsplit
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
from uuid import uuid4

import psycopg
from psycopg import sql

from . import backup
from .db_grants import rehearsal_grants
from .stack import edge, managed
from .private import DB, ROLES, options
from .rehearsal import clean_env, ports
from .sandbox import ROOT


def serve_profiles(configs):
    with tempfile.TemporaryDirectory(dir=ROOT/".tmp") as tmp, ExitStack() as stack:
        folder = Path(tmp)
        backup.command([backup.OPENSSL,"req","-x509","-newkey","rsa:2048","-nodes","-days","1",
                        "-subj","/CN=synthetic-edge","-addext",
                        "subjectAltName=DNS:shop.example.invalid,DNS:team.example.invalid",
                        "-keyout",folder/"demo.key","-out",folder/"demo.pem"])
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        tls.load_verify_locations(cafile=str(folder/"demo.pem"))
        routes = []
        for portal, data in configs.items():
            path = folder/(portal+".json")
            path.write_text(json.dumps(data),encoding="utf8")
            child = subprocess.Popen([sys.executable,"-m","m1.private","serve",portal],
                                     env=clean_env() | {"PRIVATE_CONFIG":str(path)},
                                     stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True)
            stack.enter_context(managed(child))
            routes.append(dict(origin=data[portal],guard=data["guard"],upstream=data["upstream"]))

        def check(portal, path, status, method="GET"):
            origin = configs[portal][portal]
            conn = HTTPSConnection(urlsplit(origin).netloc,timeout=14,context=tls)
            conn._create_connection = lambda a,*args: socket.create_connection(("127.0.0.1",a[1]),*args)
            try:
                conn.request(method,path,headers={"Origin":origin,"X-Forwarded-Proto":"http",
                                                  "X-ODE-Guard":"untrusted"})
                result = conn.getresponse()
                if result.status != status or "no-store" not in result.getheader("Cache-Control",""):
                    raise AssertionError(f"{portal} {path} got {result.status}, expected {status}")
            finally:
                conn.close()

        with edge(folder,routes):
            for portal in configs:
                check(portal,"/live",200)
            check("customer","/ready",503)
            check("customer","/",503)
            check("customer","/v1/auth/customer/challenges",403,"POST")
            check("staff","/ready",200)
            check("staff","/workforce.js",200)
            check("staff","/v1/workforce/session",401)
            check("staff","/v1/workforce/login",403,"POST")
        # A listening socket which never replies must not tie up the edge indefinitely.
        with socket.socket() as stalled:
            stalled.bind(("127.0.0.1",0))
            stalled.listen()
            routes[1]["upstream"] = stalled.getsockname()[1]
            with edge(folder,routes):
                start = time.monotonic()
                check("staff","/live",504)
                elapsed = time.monotonic()-start
                if not 9 <= elapsed <= 13:
                    raise AssertionError("upstream deadline not enforced")
        print(f"PASS staging TLS: customer fenced, staff ready, spoof stripped, CSRF denied; stalled 504 {elapsed:.2f}s")


def backup_cli(db, port, instance, site):
    password = secrets.token_hex(32)
    verifier = db.pgconn.encrypt_password(password.encode(),b"ode_backup",b"scram-sha-256")
    db.execute(sql.SQL("CREATE ROLE ode_backup LOGIN PASSWORD {}").format(sql.Literal(verifier.decode())))
    db.execute("""GRANT CONNECT ON DATABASE ode_private TO ode_backup;
                  GRANT USAGE ON SCHEMA public,ode_shift,ode_setup TO ode_backup;
                  GRANT SELECT ON ALL TABLES IN SCHEMA public,ode_shift,ode_setup TO ode_backup;
                  GRANT SELECT ON ALL SEQUENCES IN SCHEMA public,ode_shift,ode_setup TO ode_backup""")
    dest = Path(tempfile.mkdtemp(dir=ROOT/".tmp",prefix="private-points-"))
    vault = Path(tempfile.mkdtemp(dir=ROOT/".tmp",prefix="private-vault-"))
    key, cert = vault/"recovery.key", vault/"recipient.pem"
    backup.command([backup.OPENSSL,"req","-x509","-newkey","rsa:3072","-nodes","-days","1",
                    "-subj","/CN=synthetic-recovery","-keyout",key,"-out",cert])
    location = dict(BACKUP_DESTINATION=str(dest))
    cmd = [sys.executable,"-m","m1.backup"]
    source = location | dict(BACKUP_PORT=str(port),BACKUP_INSTANCE=str(instance),BACKUP_SITE=str(site),
                             BACKUP_CERT=str(cert),BACKUP_PASSWORD=password)
    subprocess.run([*cmd,"create"],env=clean_env() | source,check=True,stdout=subprocess.DEVNULL)
    subprocess.run([*cmd,"check"],env=clean_env() | location | {"BACKUP_MAX_SECONDS":"120"},
                   check=True,stdout=subprocess.DEVNULL)
    point, = dest.glob("point-*")
    digest = backup.inspect_point(point)["sha256"]
    backup.write_new(vault/"digest",digest.encode())
    subprocess.run([*cmd,"restore"],check=True,env=clean_env() | dict(
        RECOVERY_POINT=str(point),RECOVERY_DIGEST=digest,RECOVERY_KEY=str(key)))
    print("PASS private backup CLI: dedicated read login, monitored point and no-login restore")


def run(port, admin, checkout):
    credentials = dict(host="127.0.0.1", port=port, user="ode_fixture", password=admin)
    operator = secrets.token_hex(32)
    with psycopg.connect(**credentials, dbname="postgres", autocommit=True) as db:
        verifier = db.pgconn.encrypt_password(operator.encode(), b"ode_operator", b"scram-sha-256")
        db.execute(sql.SQL("CREATE ROLE ode_operator LOGIN PASSWORD {}").format(sql.Literal(verifier.decode())))
        db.execute("CREATE ROLE ode_provision")
        db.execute("CREATE DATABASE ode_private TEMPLATE ode_m1_test")
        db.execute("REVOKE CONNECT ON DATABASE ode_private FROM PUBLIC")
        db.execute("GRANT CONNECT ON DATABASE ode_private TO ode_checkout,ode_operator")
    site, instance = uuid4(), uuid4()
    with psycopg.connect(**credentials, dbname=DB, autocommit=True) as db:
        rehearsal_grants(db)
        db.execute("""CREATE SCHEMA ode_shift;
            CREATE TABLE ode_shift.marker(instance uuid PRIMARY KEY, site_id uuid NOT NULL);
            GRANT USAGE ON SCHEMA ode_shift TO ode_operator,ode_checkout;
            GRANT SELECT ON ode_shift.marker TO ode_operator,ode_checkout""")
        db.execute("INSERT INTO ode_shift.marker VALUES (%s,%s)", (instance,site))
        db.execute("""WITH z AS (INSERT INTO zone DEFAULT VALUES RETURNING id),
                      s AS (INSERT INTO seller(label,own_stock) VALUES ('Fixture',true) RETURNING id)
                      INSERT INTO site SELECT %s,z.id,s.id FROM z,s""",(site,))
        a,b,c = ports()
        d = ports()[0]
        while d in (a,b,c):
            d = ports()[0]
        config = dict(profile="private-staging", database=DB, dbPort=port, site=str(site), instance=str(instance),
                      provider="disabled", customer=f"https://shop.example.invalid:{a}",
                      staff=f"https://team.example.invalid:{b}", upstream=c, addressActive="one",
                      addressKeys={"one":base64.b64encode(secrets.token_bytes(32)).decode()},
                      proof=secrets.token_hex(32))

        def preflight(portal, expected, data, **env):
            with tempfile.TemporaryDirectory(dir=ROOT/".tmp") as tmp:
                path = Path(tmp)/"private.json"
                path.write_text(json.dumps(data), encoding="utf8")
                child = subprocess.run([sys.executable,"-m","m1.private","preflight",portal],
                                       env=clean_env() | {"PRIVATE_CONFIG":str(path)} | env,
                                       timeout=20, capture_output=True, text=True)
                if child.returncode != expected:
                    raise AssertionError(f"preflight {portal} expected {expected} got {child.returncode}")
                if expected != 1:
                    if "Validated private" not in child.stderr:
                        raise AssertionError("missing deployment check evidence")
                    print(child.stderr.strip())

        configs = {}
        for portal, role in ROLES.items():
            staff = portal == "staff"
            data = config | dict(role=role, dbPassword=operator if staff else checkout,
                                 django=secrets.token_hex(32),guard=secrets.token_hex(32))
            if staff:
                data.update(upstream=d,factorActive="local",factorKeys={"local":secrets.token_hex(32)})
            configs[portal] = data
            preflight(portal, 0 if staff else 2, data)
            for change in (dict(role="ode_fixture"),dict(customer=data["staff"]),
                           dict(customer=f"https://team.example.invalid:{a}"),dict(profile="disposable"),
                           dict(provider="local_test"),dict(debug=True),dict(addressKeys={}),
                           dict(guard=data["proof"]),dict(django=""),dict(dbPort=8765),
                           dict(staff="https://*.invalid:9900"),dict(database="ode_rehearsal")):
                try:
                    options(data | change, portal)
                except ValueError:
                    continue
                raise AssertionError("unsafe settings accepted")
            preflight(portal, 1, data | dict(instance=str(uuid4())))
            preflight(portal, 1, data, ODE_DISPLAY_TEST_CODE="fictional_only")
        serve_profiles(configs)
        backup_cli(db, port, instance, site)
        db.execute("GRANT ode_checkout TO ode_operator WITH INHERIT FALSE")
        preflight("staff", 1, data)
        db.execute("REVOKE ode_checkout FROM ode_operator")
        db.execute("DELETE FROM django_migrations WHERE name=(SELECT max(name) FROM django_migrations)")
        preflight("staff", 1, data)
    print("PASS private staging: both profiles; disabled OTP exit 2, unsafe flags, membership, identity and schema refused")
