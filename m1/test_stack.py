"""Synthetic Windows TLS stack checks. No persistent input paths or credentials."""
from http.client import HTTPConnection, HTTPSConnection
import secrets
import socket
import unittest
from unittest.mock import patch
from uuid import uuid4

from . import test_rehearsal as fixture
from .stack import ProxyShift
from .rehearsal import ports
from .upstream import serve


class StackTests(unittest.TestCase):
    def test_drain(self):
        # Exercise the I/O thread with idle sockets at shutdown. No test route.
        for _ in range(12):
            port = ports()[0]
            with socket.socket() as idle:
                serve(None,port,secrets.token_hex(32),lambda: idle.connect(("127.0.0.1",port)))
        with patch("waitress.server.TcpWSGIServer.run",side_effect=RuntimeError("loop failed")):
            with self.assertRaisesRegex(RuntimeError,"loop failed"):
                serve(None,ports()[0],secrets.token_hex(32),lambda: None)

    def test_https(self):
        flow = fixture.Rehearsal()
        shift = flow.shift = ProxyShift(uuid4(),secrets.token_hex(32))
        shift.create(uuid4())
        with shift.running():
            shift.owner()
            flow.provision()
            flow.buyer = fixture.Portal(shift)
            flow.manager = fixture.Portal(shift,True)
            with shift.listeners() as (workers,cert):
                for role, portal, asset in (("ode_checkout",flow.buyer,"/demo.js"),
                                            ("ode_operator",flow.manager,"/workforce.js")):
                    portal.trust(cert)
                    portal.request("/")
                    portal.request(asset)
                    portal.request("/ready")
                    portal.request("/live")
                    portal.request("/owner",status=404)
                    portal.request("/mailbox",status=404)
                    other = flow.buyer if portal.staff else flow.manager
                    for headers, status in (({"Host":"bad.invalid"},400),
                                            ({"Origin":"https://"+other.host},403)):
                        conn = HTTPSConnection(portal.host,context=portal.tls,timeout=5)
                        conn._create_connection = lambda a,*args: socket.create_connection(("127.0.0.1",a[1]),*args)
                        try:
                            conn.request("GET","/live",headers=headers)
                            result = conn.getresponse()
                            self.assertEqual(result.status,status)
                            self.assertIn("no-store",result.getheader("Cache-Control",""))
                        finally:
                            conn.close()
                    conn = HTTPConnection("127.0.0.1",shift.routes[role]["upstream"],timeout=5)
                    try:
                        conn.request("GET","/live",headers={"Host":portal.host,"X-Forwarded-Proto":"https",
                                     "Forwarded":"proto=https","X-ODE-Scheme":"https","X-ODE-Guard":"fake"})
                        self.assertEqual(conn.getresponse().status,403)
                    finally:
                        conn.close()
                flow.buyer.request("/v1/auth/customer/verify", flow.challenge(flow.buyer,workers))
                flow.begin(cert)
        with shift.running(), shift.listeners() as (_,cert):
            flow.buyer.trust(cert)
            flow.finish(cert)
        print("PASS Waitress + Node verified TLS, origins/Host, proxy spoof denial, assets, sessions/TOTP, restart and COD")


if __name__ == "__main__":
    unittest.main(verbosity=2)
