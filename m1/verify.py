"""Run the local release checks as peers, never inside another database runner."""
from pathlib import Path
import subprocess
import sys


CHECKS = (
    ("sandbox", "m1.sandbox", "test"),
    ("catalogue", "m1.test_catalogue_import"),
    ("local owner", "m1.test_local_owner"),
    ("customer + P2-02", "m1.sandbox", "browser-smoke"),
    ("operator portals", "m1.sandbox", "operator-smoke"),
    ("workforce boundaries", "m1.sandbox", "workforce-smoke"),
    ("two shops", "m1.sandbox", "two-vendor-smoke"),
)


def main():
    result = 0
    for label, *args in CHECKS:
        if result:
            print("SKIPPED (previous failure):", label, flush=True)
            continue
        print("RUN:", label, flush=True)
        result = subprocess.run([sys.executable, "-m", *args], cwd=Path(__file__).resolve().parents[1]).returncode
        print("FAILED:" if result else "PASS:", label, flush=True)
    return result


if __name__ == "__main__":
    sys.exit(main())
