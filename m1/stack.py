"""Synthetic HTTPS supervisor: same workers, credentials and OTP pipe as rehearsal."""
from contextlib import contextmanager, ExitStack
import json
from multiprocessing import Pipe
from pathlib import Path
import secrets
import subprocess
import tempfile

from .rehearsal import Shift, ROLES, ROOT, clean_env, ports


@contextmanager
def managed(child):
    try:
        if child.stdout.readline().strip() != "ready":
            raise RuntimeError("worker or edge failed to start")
        yield child
    finally:
        child.stdin.close()
        try:
            result = child.wait(timeout=35)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait()
            raise
        finally:
            child.stdout.close()
        if result:
            raise RuntimeError("unclean worker shutdown")


@contextmanager
def edge(folder, routes):
    config = json.dumps(dict(cert=str(folder/"demo.pem"),key=str(folder/"demo.key"),routes=routes))
    command = ["node", ROOT/"scripts/private-edge.mjs"]
    subprocess.run([*command,"--check"], input=config+"\n", text=True, check=True, env=clean_env(),
                   stdout=subprocess.DEVNULL, timeout=10)
    child = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             text=True, env=clean_env())
    child.stdin.write(config+"\n")
    child.stdin.flush()
    with managed(child):
        yield


class ProxyShift(Shift):
    def start_worker(self, role, sender=None, *, module="m1.upstream", extra=None):
        route = self.routes[role]
        return self.worker(role, self.tls_folder, sender, module=module, extra={
            "UPSTREAM_PORT":str(route["upstream"]), "EDGE_GUARD":route["guard"], **(extra or {})})

    @contextmanager
    def listeners(self):
        from .browser_demo import tls_context
        with tempfile.TemporaryDirectory(dir=self.folder) as tmp, ExitStack() as stack:
            self.tls_folder = folder = Path(tmp)
            tls_context(folder)
            back = ports()[:2]
            while set(back) & {self.port,self.staff,self.customer}:
                back = ports()[:2]
            self.routes = {}
            workers = {}
            receiver, sender = Pipe(duplex=False)
            self.receiver = stack.enter_context(receiver)
            stack.enter_context(sender)
            for role, host, port in zip(ROLES, (f"localhost:{self.customer}", f"127.0.0.1:{self.staff}"), back):
                self.routes[role] = dict(origin="https://"+host, upstream=port, guard=secrets.token_hex(32))
                workers[role] = stack.enter_context(managed(self.start_worker(role, sender)))
            stack.enter_context(edge(folder,list(self.routes.values())))
            print(f"Waitress behind TLS: customer https://localhost:{self.customer}/ staff https://127.0.0.1:{self.staff}/")
            yield workers, folder/"demo.pem"
