"""Small-site logical recovery points. No restore-in-place or automatic pruning."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile
import time
from uuid import UUID, uuid4

import psycopg

from .rehearsal import clean_env, migrations, ports
from .sandbox import PG, ROOT

OPENSSL = shutil.which("openssl") or r"C:\Program Files\Git\usr\bin\openssl.exe"
TARGET = "ode_restore_check"


def binary(name):
    return PG/(name+".exe") if os.name == "nt" else name


def command(args, *, env=None, data=b"", cwd=None):
    # Windows postgres inherits pg_ctl's pipes; waiting for EOF on a captured
    # pipe would block until the very server we just started has shut down.
    output = subprocess.DEVNULL if Path(args[0]).stem == "pg_ctl" else subprocess.PIPE
    result = subprocess.run(args, env=env or clean_env(), input=data, stdout=output,
                            stderr=subprocess.DEVNULL, cwd=cwd, timeout=180)
    if result.returncode:
        raise RuntimeError(f"{Path(args[0]).stem} failed ({result.returncode})")
    return result.stdout


def write_new(path, content):
    with path.open("xb") as out:
        out.write(content)
        out.flush()
        os.fsync(out.fileno())


@contextmanager
def exclusive(destination):
    # One independent destination per site. Never steal an abandoned lock.
    lock = destination/"in-progress"
    lock.mkdir()
    try:
        yield
    finally:
        lock.rmdir()


def capture(destination: Path, certificate: Path, login: dict, *, identity=None) -> Path:
    if not destination.is_absolute() or not certificate.is_absolute():
        raise ValueError("absolute paths required")
    with exclusive(destination):
        point = destination/f"point-{time.time_ns():020}-{uuid4()}"
        point.mkdir()
        try:
            if identity is not None:
                with psycopg.connect(**login) as db:
                    if db.execute("""SELECT instance,site_id,current_user,rolsuper FROM ode_shift.marker
                            JOIN pg_roles ON rolname=current_user""").fetchall() != [
                            (*identity,"ode_backup",False)]:
                        raise ValueError("wrong backup source")
                    schema(db)
            # Conservative age: sample before pg_dump takes its consistent snapshot.
            boundary = time.time()
            env = clean_env() | dict(PGHOST="127.0.0.1", PGPORT=str(login["port"]), PGUSER=login["user"],
                                     PGPASSWORD=login["password"], PGCONNECT_TIMEOUT="4")
            archive = command([binary("pg_dump"),"--no-password","--format=custom","--lock-wait-timeout=5s",
                               "--exclude-table-data=public.customer_session",
                               "--exclude-table-data=public.workforce_session", login["dbname"]], env=env)
            encrypted = command([OPENSSL,"cms","-encrypt","-binary","-aes-256-gcm","-outform","DER",
                                 "-recip",certificate],data=archive)
            write_new(point/"site.cms",encrypted)
            manifest = dict(start=boundary, completed=time.time(), sha256=hashlib.sha256(encrypted).hexdigest(),
                            schema=migrations())
            write_new(point/"complete.json",json.dumps(manifest).encode())
            return point
        except BaseException:
            write_new(point/"failed",b"failed")
            raise


def inspect_point(point: Path, *, maximum_age=None):
    if (point/"failed").exists() or not (point/"complete.json").is_file():
        raise ValueError("failed or incomplete recovery point")
    marker = json.loads((point/"complete.json").read_bytes())
    age = time.time()-marker["start"]
    if (not 0 <= age or not marker["start"] <= marker["completed"] <= time.time()
            or maximum_age is not None and not 0 <= age <= maximum_age):
        raise ValueError("stale or invalid recovery point")
    if marker["schema"] != migrations():
        raise ValueError("schema prerequisite mismatch")
    if hashlib.sha256((point/"site.cms").read_bytes()).hexdigest() != marker["sha256"]:
        raise ValueError("damaged recovery point")
    return marker


def latest(destination, seconds):
    if (destination/"in-progress").exists():
        raise ValueError("backup running or interrupted")
    point = max(destination.glob("point-*"))
    return inspect_point(point,maximum_age=seconds)


def decrypt(point, key, trusted_digest):
    # A public encryption certificate is not proof of sender. Require a digest
    # retained independently of the copy before accepting any executable SQL.
    marker = inspect_point(point)
    encrypted = (point/"site.cms").read_bytes()
    if marker["sha256"] != trusted_digest or hashlib.sha256(encrypted).hexdigest() != trusted_digest:
        raise ValueError("untrusted archive")
    if not key.is_file():
        raise ValueError("missing recovery key")
    return command([OPENSSL,"cms","-decrypt","-binary","-inform","DER","-inkey",key],data=encrypted,
                   cwd=point)


@contextmanager
def empty_cluster():
    # No caller-supplied data directory, existing database, role password or port.
    base = ROOT/".tmp/m1-clusters"
    base.mkdir(parents=True,exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="recovered-",dir=base))
    data = folder/"data"
    port = ports()[0]
    password = secrets.token_hex(32)
    with tempfile.NamedTemporaryFile(dir=folder,delete_on_close=False) as temp:
        temp.write(password.encode())
        temp.close()
        command([binary("initdb"),"-D",data,"-U","ode_fixture","-A","scram-sha-256",
                 "--pwfile",temp.name,"--locale=C","--encoding=UTF8"],cwd=folder)
    ctl = [binary("pg_ctl"),"-D",data,"-w"]
    command([*ctl,"-l",folder/"server.log","-o",f"-h 127.0.0.1 -p {port} -c log_min_error_statement=panic "
             "-c log_parameter_max_length_on_error=0","start"],cwd=folder)
    try:
        login = dict(host="127.0.0.1",port=port,user="ode_fixture",password=password,connect_timeout=4)
        with psycopg.connect(**login,dbname="postgres",autocommit=True) as db:
            if Path(db.execute("SHOW data_directory").fetchone()[0]).resolve() != data.resolve():
                raise ValueError("unexpected recovery cluster")
            db.execute("CREATE DATABASE ode_restore_check ALLOW_CONNECTIONS false")
            db.execute("REVOKE CONNECT ON DATABASE ode_restore_check FROM PUBLIC")
            db.execute("ALTER DATABASE ode_restore_check ALLOW_CONNECTIONS true")
        yield login | {"dbname":TARGET}
    finally:
        command([*ctl,"-m","fast","stop"],cwd=folder)
        print("Stopped fenced recovery cluster:",folder)


def load_empty(login, archive, cwd):
    with psycopg.connect(**login) as db:
        if db.execute("""SELECT current_database()<>%s OR EXISTS (
                SELECT FROM pg_class WHERE relnamespace='public'::regnamespace)
                OR EXISTS (SELECT FROM pg_namespace WHERE nspname IN ('ode_setup','ode_shift'))""",
                      (TARGET,)).fetchone()[0]:
            raise ValueError("restore requires unused target")
    env = clean_env() | dict(PGHOST="127.0.0.1",PGPORT=str(login["port"]),PGUSER="ode_fixture",
                             PGPASSWORD=login["password"],PGCONNECT_TIMEOUT="4")
    command([binary("pg_restore"),"--no-password","--no-owner","--exit-on-error","--single-transaction",
             "--dbname",TARGET],env=env,data=archive,cwd=cwd)


def schema(db):
    if [r[0] for r in db.execute("SELECT name FROM django_migrations WHERE app='m1' ORDER BY name")] != migrations():
        raise ValueError("incorrect recovered migration history")
    db.execute("SELECT site_id FROM intake_state LIMIT 0")
    db.execute("SELECT order_id FROM shortage_hold LIMIT 0")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("create","check","restore"))
    args = parser.parse_args()
    try:
        if args.action == "restore":
            point = Path(os.environ["RECOVERY_POINT"]).resolve(strict=True)
            archive = decrypt(point,Path(os.environ["RECOVERY_KEY"]),os.environ["RECOVERY_DIGEST"])
            with empty_cluster() as login:
                with psycopg.connect(**login) as db:
                    db.execute("""CREATE ROLE ode_operator; CREATE ROLE ode_checkout;
                                  CREATE ROLE ode_provision; CREATE ROLE ode_backup""")
                load_empty(login, archive, point)
                with psycopg.connect(**login) as db:
                    schema(db)
                    from .restore_drill import quarantine
                    quarantine(db)
            return 0
        dest = Path(os.environ["BACKUP_DESTINATION"])
        if args.action == "check":
            marker = latest(dest,int(os.environ["BACKUP_MAX_SECONDS"]))
        else:
            if any(k.upper().startswith("PG") for k in os.environ):
                raise ValueError("ambient connection overrides")
            login = dict(host="127.0.0.1",port=int(os.environ["BACKUP_PORT"]),user="ode_backup",
                         password=os.environ["BACKUP_PASSWORD"],dbname="ode_private",connect_timeout=4)
            if login["port"] in (8765,8766) or not login["password"]:
                raise ValueError("invalid source")
            identity = UUID(os.environ["BACKUP_INSTANCE"]),UUID(os.environ["BACKUP_SITE"])
            marker = inspect_point(capture(dest,Path(os.environ["BACKUP_CERT"]),login,identity=identity))
        print("Complete point",marker["start"],"SHA-256",marker["sha256"])
        return 0
    except Exception as exc:
        print("Backup check failed:",type(exc).__name__)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
