"""Local browser acceptance: provisioning console and private authenticator test adapter."""
from datetime import timedelta
import json
import os
import secrets
import subprocess
from unittest.mock import patch

from django.utils import timezone
import pyotp

from . import workforce_admin, workforce_factor
from .fixture import fixture_db
from .recovery_fixture import enrol


def run(journey,other,folder,pin):
    initial = secrets.token_urlsafe(32)
    workforce_admin.bootstrap("demo-owner",initial)
    password,auth,_ = enrol("demo-owner",initial)
    instant = timezone.now()
    users = {}
    for login,role,scope in (("shop-a","vendor",journey.shop.seller),("shop-b","vendor",other.seller),
                             ("manager","manager",journey.site.site),("rider","rider",journey.site.site)):
        invitation = secrets.token_urlsafe(32)
        for action,fields in (("create",{"invitation":invitation}),("grant",{"role":role,"scope":scope})):
            instant += timedelta(seconds=30)
            with patch.object(workforce_factor,"verification_time",return_value=instant):
                workforce_admin.manage("demo-owner",password,auth.at(instant),action,login,**fields)
        users[login] = {"invitation":invitation,"password":secrets.token_urlsafe(32)}

    # Only the isolated driver receives synthetic enrolment inputs. No credential
    # in command arguments, console diagnostics, browser storage or a third-party QR service.
    env = {k:v for k,v in os.environ.items() if not k.upper().startswith(("ODE_","PG"))}
    devices = {}
    completed = []
    with subprocess.Popen(["node","scripts/operator-smoke.mjs",folder,pin],env=env,
                          stdin=subprocess.PIPE,stdout=subprocess.PIPE,text=True) as driver:
        def reply(data):
            driver.stdin.write(json.dumps(data)+"\n")
            driver.stdin.flush()
        try:
            reply({"users":users,"offers":[str(journey.shop.offer),str(other.offer)]})
            for message in driver.stdout:
                data = json.loads(message)
                if "completed" in data:
                    completed.append(data["completed"])
                    continue
                name = data["login"]
                if "setup" in data:
                    devices[name] = pyotp.TOTP(data["setup"])
                    reply(devices[name].at(timezone.now(),counter_offset=-1))
                else:
                    reply(devices[name].now())
            if driver.wait(timeout=10) or len(set(completed))!=2:
                raise RuntimeError("Operator browser acceptance failed")
        finally:
            if driver.poll() is None:
                driver.kill()
                driver.wait()
    with fixture_db() as db:
        for order,shop,amount in zip(completed,(journey.shop,other),(9500,12000),strict=True):
            rows = db.execute("""SELECT p.state,r.seller_id,c.amount_paise,a.actual_paise,
                v.login,m.login,u.login,k.manifest=h.manifest AND k.manifest=t.pickup_manifest
                FROM purchase p JOIN partner_request r ON r.order_id=p.id
                JOIN shop_ready k ON k.order_id=p.id JOIN shop_release h ON h.order_id=p.id
                JOIN delivery_task t ON t.order_id=p.id JOIN cod_collection c ON c.order_id=p.id
                JOIN cash_ack a ON a.collection_ref=c.ref
                JOIN workforce_account v ON v.principal_id=k.actor_id AND v.principal_id=h.actor_id
                JOIN workforce_account m ON m.principal_id=a.manager_id
                JOIN workforce_account u ON u.principal_id=c.rider_id AND u.principal_id=t.rider_id
                WHERE p.id=%s""",(order,)).fetchall()
            if rows!=[("delivered",shop.seller,amount,amount,"shop-a" if shop==journey.shop else "shop-b",
                       "manager","rider",True)]:
                raise AssertionError("Browser receipt, custody, actor or cash mismatch")
        if db.execute("SELECT count(*) FROM purchase").fetchone()!=(2,):
            raise AssertionError("Unexpected purchase count")
    print("PASS two customer purchases, authenticated browser custody and exact COD close: 9500 and 12000 paise.")
