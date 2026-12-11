"""Observe lock overlap in real commands without changing their SQL or authorization."""
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from threading import Event, local
from time import monotonic, sleep
from unittest.mock import patch

from django.db import connections

from .fixture import fixture_db


def observe_overlap(test, module, name, leading, trailing, *, should_block=True):
    """Pause a real request after its scoped purchase lock; observe the other backend."""
    ready, release, state = Queue(), Event(), local()
    original = getattr(module, name)

    def pause(cur, *args, **kwargs):
        order = original(cur, *args, **kwargs)
        if getattr(state, "lead", False):
            cur.execute("SELECT pg_backend_pid()")
            ready.put(cur.fetchone()[0])
            if not release.wait(15):
                raise RuntimeError("row lock test timed out")
        return order

    def run(call, lead):
        state.lead = lead
        try:
            return call()
        finally:
            connections.close_all()

    with patch.object(module, name, pause), ThreadPoolExecutor(max_workers=2) as pool:
        first_request = pool.submit(run, leading, True)
        try:
            blocker = ready.get(timeout=8)
            second_request = pool.submit(run, trailing, False)
            if should_block:
                with fixture_db() as db:
                    deadline = monotonic()+4
                    # pg_locks is live; pg_stat_activity may cache its backend
                    # list before the trailing fixture connection has opened.
                    while not db.execute("""SELECT EXISTS (SELECT 1 FROM pg_locks l
                        WHERE NOT granted AND %s=ANY(pg_blocking_pids(l.pid)))""",
                                         (blocker,)).fetchone()[0]:
                        if second_request.done():
                            second_request.result()
                            test.fail("trailing transaction finished without waiting")
                        if monotonic() >= deadline:
                            test.fail("expected another backend waiting for the leading transaction")
                        sleep(0.02)
            else:
                test.assertEqual(second_request.result(timeout=4).status_code, 200)
        finally:
            release.set()
        return first_request.result(timeout=8), second_request.result(timeout=8)
