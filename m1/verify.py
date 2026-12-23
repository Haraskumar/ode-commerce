"""Run the local release checks as peers, never inside another database runner."""
import argparse
import importlib.metadata
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]


CHECKS = (
    ("sandbox", "m1.sandbox", "test"),
    ("catalogue", "m1.test_catalogue_import"),
    ("local owner", "m1.test_local_owner"),
    ("customer + P2-02", "m1.sandbox", "browser-smoke"),
    ("operator portals", "m1.sandbox", "operator-smoke"),
    ("workforce boundaries", "m1.sandbox", "workforce-smoke"),
    ("two shops", "m1.sandbox", "two-vendor-smoke"),
    ("populated upgrade", "m1.sandbox", "delivery-upgrade"),
    ("persistent rehearsal", "m1.test_rehearsal"),
    ("grant matrix", "m1.sandbox", "grant-drill"),
    ("private staging", "m1.sandbox", "private-drill"),
    ("verified edge", "m1.test_stack"),
    ("encrypted recovery", "m1.sandbox", "restore-drill"),
    ("application crashes", "m1.test_crash"),
)

EVIDENCE = {
    "sandbox": ("test_direct_rehearsal", "test_assignment_seen_role_transitions", "Ran ", "OK"),
    "catalogue": ("Stopped isolated N1B cluster", "OK"),
    "local owner": ("Stopped isolated cluster", "OK"),
    "customer + P2-02": ("PASS P2-02", "PASS clean profile"),
    "operator portals": ("PASS R03-01", "PASS three purchases", "PASS read-only daily COD"),
    "workforce boundaries": ("PASS loopback HTTPS",),
    "two shops": ("PASS same browser order delivered",),
    "populated upgrade": ("Populated upgrade through",),
    "persistent rehearsal": ("PASS live/ready","PASS TLS MFA"),
    "grant matrix": ("PASS fresh",),
    "private staging": ("PASS staging TLS","PASS private staging","PASS private backup CLI"),
    "verified edge": ("PASS Waitress",),
    "encrypted recovery": ("PASS CMS","PASS fenced logical restore"),
    "application crashes": ("PASS 8 abrupt exits",),
}


def prerequisites():
    if sys.platform != "win32" or sys.version_info[:2] != (3,14) or not __debug__:
        raise ValueError("Windows CPython 3.14 with assertions enabled required")
    for lock in ("requirements-m1.lock","requirements-private.lock"):
        for package, version in re.findall(r"^([\w-]+)==([^ ]+)",(ROOT/lock).read_text(),re.M):
            if importlib.metadata.version(package) != version:
                raise ValueError(f"check pin for {package}")
    from .backup import OPENSSL, binary
    for tool in (OPENSSL, "node", *(binary(name) for name in ("postgres","pg_ctl","initdb","pg_dump","pg_restore"))):
        if not shutil.which(tool):
            raise ValueError(f"missing {Path(tool).name}")
    if not any((Path(os.getenv(key,""))/path).is_file() for key,path in (
            ("ProgramFiles","Google/Chrome/Application/chrome.exe"),
            ("ProgramFiles(x86)","Microsoft/Edge/Application/msedge.exe"))):
        raise ValueError("missing Chrome or Edge")
    for script in ("private-edge.mjs","operator-smoke.mjs","browser-smoke.mjs"):
        subprocess.run(["node","--check",ROOT/"scripts"/script],check=True)
    subprocess.run([sys.executable,"-m","pip","check"],check=True)


def run_check(label, args):
    from .rehearsal import clean_env
    start = time.monotonic()
    print("RUN:",label,"python -m",*args,flush=True)
    missing = set(EVIDENCE[label])
    skipped = False
    uncaught = False
    with subprocess.Popen([sys.executable,"-u","-m",*args], cwd=ROOT, env=clean_env(),
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as child:
        for raw in child.stdout:
            line = raw.decode("utf8","replace").rstrip()
            print(line,flush=True)
            missing = {marker for marker in missing if marker not in line}
            if re.search(r"^(SKIP|Ran 0 tests)|\.\.\. skipped |\bskipped=[1-9]",line,re.I):
                skipped = True
            if line.startswith(("Exception in thread ", "Traceback (most recent call last):")):
                uncaught = True
        code = child.wait()
    failed = bool(code or skipped or missing or uncaught)
    print("FAILED:" if failed else "PASS:", label, f"exit={code} {time.monotonic()-start:.1f}s",
          "skipped" if skipped else "", "uncaught error" if uncaught else "",
          "missing: "+", ".join(sorted(missing)) if missing else "",flush=True)
    return failed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fast",action="store_true",help="toolchain and syntax only; not release verification")
    args = parser.parse_args()
    try:
        prerequisites()
    except (OSError, ValueError, ImportError, importlib.metadata.PackageNotFoundError, subprocess.CalledProcessError) as exc:
        print("FAILED: prerequisites;",exc,"SKIPPED: all database and browser stages")
        return 1
    if args.fast:
        print("PASS fast prerequisites only; NOT a release check")
        return 0
    failures = []
    for label, *command in CHECKS:
        try:
            if run_check(label,command):
                failures.append(label)
        except OSError as exc:
            failures.append(label)
            print("FAILED:",label,type(exc).__name__,flush=True)
    print("FAILED: "+", ".join(failures) if failures else f"PASS all {len(CHECKS)} local stages")
    return int(bool(failures))


if __name__ == "__main__":
    sys.exit(main())
