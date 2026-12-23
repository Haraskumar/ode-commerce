"""Windows-only synthetic shift supervisor. Owns only newly created, marked clusters."""
import argparse
import base64
from contextlib import contextmanager, ExitStack
from datetime import datetime
from getpass import GetPassWarning, getpass
import ctypes
from http.client import HTTPSConnection, HTTPException
import ssl
from multiprocessing import Pipe
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import socket
import subprocess
import sys
import tempfile
from uuid import UUID, uuid4
import warnings

from django.conf import settings
from django.db import connections
import psycopg
from psycopg import sql

from . import local_owner
from .checkout import IST
from .sandbox import PG, ROOT

HOME = ROOT / ".tmp" / "m1-rehearsals"
DB = "ode_rehearsal"
ROLES = ("ode_checkout", "ode_operator", "ode_provision")


def clean_env():
    return {k:v for k,v in os.environ.items() if not k.upper().startswith(("ODE_", "PG", "DJANGO_", "PRIVATE_", "BACKUP_", "RECOVERY_", "DATABASE_URL"))}


def ports():
    with ExitStack() as stack:
        values = []
        while len(values) < 3:
            probe = stack.enter_context(socket.socket())
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
            if port not in (8765, 8766):
                values.append(port)
        return values


def migrations():
    return sorted(p.stem for p in (ROOT / "m1/migrations").glob("[0-9]*.py"))


class Shift:
    def __init__(self, instance: UUID, master: str):
        if not isinstance(instance, UUID) or not re.fullmatch("[a-fA-F0-9]{64}", master):
            raise ValueError("expected instance UUID and external 256-bit key")
        self.instance = instance
        self.folder = HOME / str(instance)
        self.data = self.folder / "data"
        if self.data.resolve() != self.data or HOME.resolve() != HOME:
            raise ValueError("unexpected data path")
        self.master = bytes.fromhex(master)
        if len(set(self.master)) < 16:
            raise ValueError("use a random rehearsal key")
        self.marker = self.folder / "rehearsal.json"

    def derive(self, purpose):
        return hmac.digest(self.master, f"rehearsal-v1:{self.instance}:{purpose}".encode(), "sha256").hex()

    def create(self, site: UUID):
        self.folder.mkdir(parents=True, exist_ok=False)
        password = secrets.token_urlsafe(32)
        with tempfile.NamedTemporaryFile(dir=self.folder, delete_on_close=False) as temp:
            temp.write(password.encode())
            temp.close()
            subprocess.run([PG/"initdb.exe", "-D", self.data, "-U", "ode_init", "-A", "scram-sha-256",
                            "--pwfile", temp.name, "--locale=C", "--encoding=UTF8"], check=True,
                           stdout=subprocess.DEVNULL, env=clean_env())
        # The synthetic business clock starts at noon IST and advances through outages.
        now = datetime.now(IST)
        offset = int((now.replace(hour=12, minute=0, second=0) - now).total_seconds())
        spec = json.dumps([str(site), ports(), offset])
        self.marker.write_text(json.dumps([spec, self.derive(spec)]), encoding="ascii")
        with self.running():
            config = dict(host="127.0.0.1", port=self.port, user="ode_init", password=password,
                          connect_timeout=3)
            with psycopg.connect(**config, dbname="postgres", autocommit=True) as db:
                if Path(db.execute("SHOW data_directory").fetchone()[0]).resolve() != self.data:
                    raise ValueError("wrong database directory")
                db.execute("CREATE DATABASE ode_rehearsal")
                db.execute("REVOKE CONNECT ON DATABASE ode_rehearsal FROM PUBLIC")
                for role in ROLES:
                    verifier = db.pgconn.encrypt_password(self.derive(role).encode(), role.encode(), b"scram-sha-256")
                    db.execute(sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                        sql.Identifier(role), sql.Literal(verifier.decode())))
                    db.execute(sql.SQL("GRANT CONNECT ON DATABASE ode_rehearsal TO {}").format(sql.Identifier(role)))
            # Isolate even migration settings from the long-lived console and HTTP processes.
            subprocess.run([sys.executable, "-m", "m1.rehearsal_setup"], check=True, env=clean_env(),
                           input=json.dumps([self.port, password, str(self.instance), str(site)]), text=True)

    def load(self):
        spec, tag = json.loads(self.marker.read_text(encoding="ascii"))
        if not hmac.compare_digest(tag, self.derive(spec)):
            raise ValueError("site/key mismatch")
        site, listeners, self.offset = json.loads(spec)
        if len(set(listeners)) != 3 or any(type(p) is not int or not 1024 <= p <= 65535
                                          or p in (8765,8766) for p in listeners):
            raise ValueError("unsafe listener")
        self.site = UUID(site)
        self.port, self.staff, self.customer = listeners

    @contextmanager
    def running(self):
        self.load()
        if subprocess.check_output([PG/"postgres.exe", "--version"], text=True, env=clean_env()).strip() != (
                "postgres (PostgreSQL) 17.12"):
            raise ValueError("wrong postgres")
        pid = self.data / "postmaster.pid"
        if pid.exists():
            raise ValueError("already running or unclean shutdown")
        command = [PG/"pg_ctl.exe", "-D", self.data, "-w"]
        subprocess.run([*command, "-l", self.folder/"postgres.log", "-o",
                        f"-h 127.0.0.1 -p {self.port} -c log_statement=none -c log_min_error_statement=panic "
                        "-c log_parameter_max_length_on_error=0", "start"], check=True, env=clean_env())
        state = pid.read_text().splitlines()
        if (Path(state[1]).resolve() != self.data or int(state[3]) != self.port
                or state[5] != "127.0.0.1" or state[7].strip() != "ready"):
            raise ValueError("cluster identity mismatch")
        try:
            yield
        finally:
            if settings.configured:
                connections.close_all()
            if pid.exists() and pid.read_text().splitlines()[:4] == state[:4]:
                subprocess.run([*command, "-m", "fast", "stop"], check=True, env=clean_env())

    def database(self, role):
        return local_owner.database(self.port, role, self.derive(role)) | {"NAME": DB}

    def owner(self):
        config = self.database("ode_provision")
        with psycopg.connect(host="127.0.0.1", port=self.port, dbname=DB, user=config["USER"],
                             password=config["PASSWORD"], connect_timeout=3) as db:
            check_database(db.cursor(), self.instance, self.site, config["USER"])
        local_owner.configure_provision(self.site, config, self.derive("console"), self.derive("factor"))

    def worker(self, role, folder, sender=None, *, module="m1.rehearsal_wsgi", extra=None):
        customer = role == "ode_checkout"
        env = clean_env() | {
            "ODE_M1_ROLE": role, "ODE_M1_PORT": str(self.port), "ODE_M1_PASSWORD": self.derive(role),
            "ODE_M1_SYNTHETIC": "rehearsal", "ODE_DEMO_PORT": str(self.staff),
            "ODE_DEMO_CUSTOMER_PORT": str(self.customer),
            "ODE_ADDRESS_PROFILE": "synthetic", "ODE_ADDRESS_SYNTHETIC_ACTIVE": "shift",
            "ODE_ADDRESS_SYNTHETIC_KEYS": json.dumps({
                "shift": base64.b64encode(bytes.fromhex(self.derive("address"))).decode()}),
            "ODE_SHIFT_INSTANCE": str(self.instance), "ODE_SHIFT_SITE": str(self.site),
            "ODE_SHIFT_DJANGO": self.derive("django:"+role), "ODE_SHIFT_DELIVERY": self.derive("proof"),
            "ODE_SHIFT_OFFSET": str(self.offset),
            ("ODE_SHIFT_LOGIN" if customer else "ODE_SHIFT_FACTOR"): self.derive("login" if customer else "factor"),
        }
        startup = subprocess.STARTUPINFO()
        if customer:
            handle = sender.fileno()
            os.set_handle_inheritable(handle, True)
            startup.lpAttributeList = {"handle_list":[handle]}
            env["ODE_SHIFT_PIPE"] = str(handle)
        try:
            env.update(extra or {})
            return subprocess.Popen([sys.executable, "-m", module, str(folder)],
                                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                    env=env, startupinfo=startup)
        finally:
            if customer:
                sender.close()

    def message(self, workers, suffix="00"):
        if not re.fullmatch("[0-9]{2}", suffix):
            raise ValueError("invalid fictional number")
        stream = workers["ode_checkout"].stdin
        stream.write(suffix+"\n")
        stream.flush()
        if not self.receiver.poll(5):
            raise RuntimeError("test channel unavailable")
        return json.loads(self.receiver.recv_bytes(256))

    @contextmanager
    def listeners(self):
        from .browser_demo import tls_context
        with tempfile.TemporaryDirectory(dir=self.folder) as tmp, ExitStack() as stack:
            folder = Path(tmp)
            tls_context(folder)
            workers = {}
            receiver, sender = Pipe(duplex=False)
            self.receiver = stack.enter_context(receiver)
            stack.enter_context(sender)
            for role in ROLES[:2]:
                child = stack.enter_context(self.worker(role, folder, sender))
                stack.callback(child.stdin.close)
                if child.stdout.readline().strip() != "ready":
                    raise RuntimeError("worker refused startup")
                workers[role] = child
            print(f"Staff https://127.0.0.1:{self.staff}/ | Customer https://localhost:{self.customer}/", flush=True)
            yield workers, folder/"demo.pem"


def check_database(cur, instance, site, role, *, database=DB):
    cur.execute("""SELECT current_database(),current_user,instance,site_id,rolsuper,rolcreaterole,rolcreatedb
        FROM ode_shift.marker JOIN pg_roles ON rolname=current_user""")
    if cur.fetchall() != [(database,role,instance,site,False,False,False)]:
        raise ValueError("wrong database or role")
    cur.execute("SELECT name FROM django_migrations WHERE app='m1' ORDER BY name LIMIT 256")
    if [row[0] for row in cur.fetchall()] != migrations():
        raise ValueError("schema mismatch")
    if role != "ode_provision":
        cur.execute("SELECT id FROM site LIMIT 2")
        if cur.fetchall() != [(site,)]:
            raise ValueError("expected one provisioned site")
        cur.execute("""SELECT has_table_privilege('assignment_seen','INSERT'),
            has_table_privilege('customer_session','INSERT'), has_table_privilege('workforce_session','INSERT'),
            has_table_privilege('cash_ack','INSERT'), has_table_privilege('purchase','INSERT')""")
        staff = role == "ode_operator"
        if cur.fetchone() != (staff,not staff,staff,staff,not staff):
            raise ValueError("runtime grant mismatch")


def status(shift, cert):
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cafile=str(cert))
    for label,host,port in (("customer","localhost",shift.customer),("staff","127.0.0.1",shift.staff)):
        for path in ("live","ready"):
            conn = HTTPSConnection("127.0.0.1",port,timeout=6,context=context)
            try:
                conn.request("GET","/"+path,headers={"Host":f"{host}:{port}"})
                result = conn.getresponse()
                print(label,path,result.status,result.getheader("X-Request-ID"))
            except (OSError,HTTPException):
                print(label,path,"listener/TLS unavailable")
            finally:
                conn.close()


def supervise(shift):
    while True:
        with shift.running():
            if not settings.configured:
                shift.owner()
            with shift.listeners() as (workers, cert):
                while True:
                    command = input("status | code | owner | restart | stop > ").strip()
                    if command in ("stop", "restart"):
                        break
                    if command == "code":
                        message = shift.message(workers)
                        if message:
                            # Private Windows test display, no stdout, file or browser mailbox.
                            ctypes.windll.user32.MessageBoxW(None, message[1], "Fictional customer login", 0)
                            del message
                        else:
                            print("No current test delivery.")
                    if command == "owner":
                        local_owner.console()
                    if command == "status":
                        status(shift,cert)
        if command == "stop":
            return


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("init","console","start","stack"))
    parser.add_argument("id", type=UUID, help="site UUID for init, rehearsal UUID otherwise")
    args = parser.parse_args()
    if not sys.stdin.isatty() or any(k.upper().startswith(("PG","ODE_","DJANGO_")) for k in os.environ):
        raise SystemExit("Use a private, clean terminal")
    warnings.simplefilter("error", GetPassWarning)
    factory = Shift
    if args.action == "stack":
        from .stack import ProxyShift
        factory = ProxyShift
    shift = factory(uuid4() if args.action=="init" else args.id, getpass("External rehearsal key (64 hex): "))
    if args.action=="init":
        shift.create(args.id)
        print("Rehearsal ID:", shift.instance)
    elif args.action=="console":
        with shift.running():
            shift.owner()
            local_owner.console()
    else:
        supervise(shift)


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt) as exc:
        raise SystemExit(f"Rehearsal stopped ({type(exc).__name__}). Check profile, ports, schema and grants.") from None
