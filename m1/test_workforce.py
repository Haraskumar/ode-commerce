"""Disposable workforce request and SQL boundaries. Never print a credential on failure."""
from datetime import timedelta
import json
import hashlib
import secrets
import unittest
import pyotp
from Cryptodome.Cipher import AES
from unittest.mock import patch
from uuid import uuid4

from django.db import ProgrammingError, connection, transaction
from django.test import Client, override_settings
from django.utils import timezone

from . import vendor, workforce, workforce_admin, workforce_factor
from .checkout import Denied
from .fixture import fixture_db, insert
from .lock_fixture import observe_overlap
from .packing_fixture import checked
from .web_config import AUTHORITY, COOKIE, ORIGIN, WORKFORCE_COOKIE, WORKFORCE_SETTINGS


def invite(login):
    token = secrets.token_urlsafe(32)
    with fixture_db() as db:
        principal = insert(db,"principal",enabled=True)
        db.execute("""INSERT INTO workforce_account(principal_id,login,invitation,invite_until)
                      VALUES (%s,%s,%s,%s)""",
                   (principal,login,workforce.digest(token),timezone.now()+timedelta(minutes=5)))
    return principal,token


class WorkforceFoundationTests(unittest.TestCase):
    def test_smoke_device_crosses_confirmation_boundary(self):
        from .workforce_smoke import SmokeDevice

        auth = pyotp.TOTP(pyotp.random_base32())
        device = SmokeDevice(auth)
        start = timezone.now().replace(second=29, microsecond=999000)
        arrival = start+timedelta(milliseconds=5)
        with patch("m1.workforce_smoke.timezone.now",side_effect=[start,arrival]):
            confirmation, login = device.next_code(), device.next_code()
        # The old previous-window confirmation was now two steps behind.
        self.assertTrue(auth.verify(confirmation,for_time=arrival,valid_window=1))
        self.assertEqual(device.last,auth.timecode(arrival))
        self.assertTrue(auth.verify(login,for_time=arrival,valid_window=0))

    def test_assignment_seen_role_transitions(self):
        from psycopg import errors, sql
        from .db_grants import runtime_grants

        with fixture_db() as db, db.transaction(force_rollback=True):
            db.execute("CREATE ROLE ode_operator IN ROLE ode_checkout")
            modes = [(True, False), (False, False), (True, True)]
            for before in modes:
                for after in modes:
                    for workforce_mode, combined in (before, after, after):
                        runtime_grants(db, workforce=workforce_mode, combined=combined)
                    for role in ("ode_checkout", "ode_operator"):
                        # Non-combined workforce tests intentionally share the checkout role.
                        allowed = after[0] and (not after[1] or role == "ode_operator")
                        with db.transaction(force_rollback=True):
                            db.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(role)))
                            for statement in ("SELECT * FROM assignment_seen LIMIT 0",
                                              "INSERT INTO assignment_seen SELECT * FROM assignment_seen LIMIT 0"):
                                if allowed:
                                    db.execute(statement)
                                else:
                                    with self.assertRaises(errors.InsufficientPrivilege), db.transaction():
                                        db.execute(statement)
                            for operation in ("SELECT", "INSERT", "UPDATE", "DELETE", "TRUNCATE"):
                                self.assertEqual(db.execute(
                                    "SELECT has_table_privilege('assignment_seen',%s)", (operation,)
                                ).fetchone()[0], allowed and operation in ("SELECT","INSERT"))

    def test_password_and_one_time_activation(self):
        login = "individual"
        principal,token = invite(login)
        password = secrets.token_urlsafe(32)
        with transaction.atomic(), connection.cursor() as cur:
            for invalid in ("short", "1"*20, login+password):
                with self.assertRaises(Denied) as bad:
                    workforce.activate(cur,login,token,invalid)
                self.assertEqual(bad.exception.status,400)
            with self.assertRaises(Denied):
                workforce.activate(cur,login,secrets.token_urlsafe(32),password)
            self.assertEqual(workforce.activate(cur,login,token,password),principal)
            with self.assertRaises(Denied):
                workforce.activate(cur,login,token,password)
            account = workforce.by_name(cur,login)
            self.assertIsNone(account["invitation"])
            self.assertIsNone(account["factor"])
            self.assertTrue(account["password_hash"].startswith("pbkdf2_sha256$"))
            workforce.verify_password(account,password)
            for candidate in (account,None):
                with self.assertRaises(Denied) as bad:
                    workforce.verify_password(candidate,secrets.token_urlsafe(32))
                self.assertEqual(bad.exception.body,{"error":"authentication_failed"})

    def test_disabled_expired_and_suspended(self):
        for condition in ("disabled","expired","suspended"):
            principal,token = invite(condition)
            with fixture_db() as db:
                if condition=="disabled":
                    db.execute("UPDATE principal SET enabled=false WHERE id=%s",(principal,))
                elif condition=="expired":
                    db.execute("UPDATE workforce_account SET invite_until=now() WHERE principal_id=%s",(principal,))
                else:
                    db.execute("UPDATE workforce_account SET suspended=true WHERE principal_id=%s",(principal,))
            with self.assertRaises(Denied) as denial, transaction.atomic(), connection.cursor() as cur:
                workforce.activate(cur,condition,token,secrets.token_urlsafe(32))
            self.assertEqual(denial.exception.status,401)

    @override_settings(WORKFORCE_ACCOUNT_LIMIT=2,WORKFORCE_PEER_LIMIT=3)
    def test_throttle_across_peers_and_accounts(self):
        workforce.throttle("peer-a","limited")
        workforce.throttle("peer-b","limited")
        with self.assertRaises(Denied) as limited:
            workforce.throttle("peer-a","limited")
        self.assertEqual(limited.exception.status,429)
        workforce.throttle("peer-a","other")
        with self.assertRaises(Denied):
            workforce.throttle("peer-a","another")

    def test_runtime_cannot_provision_or_rewrite_audit(self):
        for sql in ("INSERT INTO workforce_account DEFAULT VALUES",
                    "UPDATE workforce_account SET is_owner=true WHERE false",
                    "UPDATE workforce_account SET suspended=false WHERE false",
                    "INSERT INTO staff_grant DEFAULT VALUES","INSERT INTO vendor_grant DEFAULT VALUES",
                    "INSERT INTO workforce_admin_event DEFAULT VALUES",
                    "DELETE FROM workforce_admin_event","DELETE FROM workforce_security_event"):
            with self.assertRaises(ProgrammingError) as denial, transaction.atomic(), connection.cursor() as cur:
                cur.execute(sql)
            self.assertEqual(denial.exception.__cause__.sqlstate,"42501")


class WorkforceAdminTests(unittest.TestCase):
    def test_bootstrap_owner_commands_and_withdrawal(self):
        self.enterContext(patch.object(workforce_factor,"verification_time",lambda:Authenticator.now))
        with fixture_db() as db:
            seller = insert(db,"seller",label="Authorized shop",own_stock=False)
            own = insert(db,"seller",label="ODE",own_stock=True)
            zone = insert(db,"zone",active=True)
        token = secrets.token_urlsafe(32)
        owner = workforce_admin.bootstrap("owner",token)
        with self.assertRaises(Denied):
            workforce_admin.bootstrap("other-owner",secrets.token_urlsafe(32))
        with override_settings(**WORKFORCE_SETTINGS):
            root = Worker()
            root.start("owner",token)
            root.confirm()
            for path in ("/v1/vendor/offers","/v1/staff/delivery/orders","/v1/staff/delivery/tasks",AUTH+"board"):
                checked(root.get(path),403)
            with self.assertRaises(Denied):
                workforce_admin.bootstrap("http-owner",token)
        def command(step, action, **kw):
            return workforce_admin.manage("owner",root.password,root.codes[step],action,"operator",**kw)

        with self.assertRaises(Denied):
            command(0,"create",invitation=secrets.token_urlsafe(32))
        with self.assertRaises(Denied):
            workforce_admin.manage("owner",root.password,root.codes[1],"grant","owner",role="vendor",scope=seller)
        original,invite_token = secrets.token_urlsafe(32),secrets.token_urlsafe(32)
        target = command(1,"create",invitation=original)
        command(2,"reinvite",invitation=invite_token)
        with self.assertRaises(Denied):
            command(3,"grant",role="vendor",scope=own)
        with self.assertRaises(ValueError):
            command(4,"grant",role="owner",scope=seller)
        command(5,"grant",role="manager-zone",scope=zone)
        with override_settings(**WORKFORCE_SETTINGS):
            employee = Worker()
            checked(employee.post("activate",{"login":"operator","invitation":original,
                                             "password":secrets.token_urlsafe(32)}),401)
            employee.start("operator",invite_token)
            employee.confirm()
            checked(employee.get("/v1/staff/delivery/orders"),200)
            checked(employee.get("/v1/vendor/offers"),403)
        with self.assertRaises(Denied) as denial:
            workforce_admin.manage("operator",employee.password,employee.codes[1],"create","outsider",
                                   invitation=secrets.token_urlsafe(32))
        self.assertEqual(denial.exception.status,403)
        with self.assertRaises(Denied):
            command(6,"reinvite",invitation=secrets.token_urlsafe(32))
        command(7,"revoke",role="manager-zone",scope=zone)
        with override_settings(**WORKFORCE_SETTINGS):
            checked(employee.get(),401)
        command(8,"grant",role="vendor",scope=seller)
        with override_settings(**WORKFORCE_SETTINGS):
            checked(employee.signin(employee.codes[2]),200)
            checked(employee.get("/v1/vendor/offers"),200)
            checked(employee.get("/v1/staff/delivery/orders"),403)
        command(9,"suspend")
        with override_settings(**WORKFORCE_SETTINGS):
            checked(employee.get(),401)
            checked(employee.signin(employee.codes[3]),401)
        with fixture_db() as db:
            actions = db.execute("""SELECT action FROM workforce_admin_event WHERE actor_id=%s AND target_id=%s
                AND happened_at IS NOT NULL AND reason<>'' ORDER BY happened_at""",(owner,target)).fetchall()
            self.assertEqual([row[0] for row in actions],["create","reinvite","grant","revoke","grant","suspend"])
            self.assertFalse(db.execute("""SELECT EXISTS(SELECT FROM vendor_grant
                WHERE principal_id=%s AND ended_at IS NULL)""",(target,)).fetchone()[0])
        # New budget window for the recovery exercise. An old enrolment cannot
        # finish after the invitation has been replaced.
        with patch("m1.workforce.timezone.now",return_value=timezone.now()+timedelta(minutes=6)):
            def recovery(step,action,**kw):
                return workforce_admin.manage("owner",root.password,root.codes[step],action,"pending",**kw)
            one,two = secrets.token_urlsafe(32),secrets.token_urlsafe(32)
            recovery(10,"create",invitation=one)
            with override_settings(**WORKFORCE_SETTINGS):
                pending = Worker()
                pending.start("pending",one)
            recovery(11,"reinvite",invitation=two)
            with override_settings(**WORKFORCE_SETTINGS):
                checked(pending.post("confirm",{"code":pending.codes[0]}),401)
                pending.start("pending",two)
                pending.confirm()
            def hold():
                try:
                    recovery(12,"hold-password")
                    return 200
                except Denied as denied:
                    return denied.status
            self.assertEqual(observe_overlap(self,workforce_admin,"apply_change",hold,hold),(200,401))
            state = recovery(13,"status")
            self.assertEqual((state["status"],state["reason"],state["suspended"]),( "held","forgotten_password",True))
            with override_settings(**WORKFORCE_SETTINGS):
                checked(pending.get(),401)
            with self.assertRaises(Denied):
                recovery(14,"reinvite",invitation=secrets.token_urlsafe(32))
            with self.assertRaises(Denied):
                recovery(15,"unsuspend")


AUTH = "/v1/workforce/"


class Authenticator:
    """Advance only the test authenticator clock. PyOTP verifies the real generated code."""
    now = timezone.now()

    def __init__(self, result):
        self.auth = pyotp.parse_uri(result["provisioningUri"])
        if self.auth.secret!=result["setupKey"] or self.auth.issuer!="ODE Workforce":
            raise AssertionError("Invalid provisioning metadata")
        self.start = timezone.now()

    def __getitem__(self, step):
        Authenticator.now = self.start+timedelta(seconds=step*30)
        return self.auth.at(Authenticator.now)


class Worker:
    def __init__(self):
        self.client = Client(enforce_csrf_checks=True,HTTP_HOST=AUTHORITY)
        self.refresh()

    def get(self, path="session", **kwargs):
        return self.client.get(path if path.startswith("/") else AUTH+path,secure=True,**kwargs)

    def refresh(self):
        self.csrf = checked(self.get("csrf"),200)["csrfToken"]

    def post(self, path, data, *, csrf=True, origin=ORIGIN, method="POST", **kwargs):
        headers = dict(kwargs)
        if origin:
            headers["HTTP_ORIGIN"] = origin
        if csrf:
            headers["HTTP_X_CSRFTOKEN"] = self.csrf
        response = self.client.generic(method,path if path.startswith("/") else AUTH+path,
            json.dumps(data),secure=True,content_type="application/json",**headers)
        if WORKFORCE_COOKIE in response.cookies:
            self.refresh()
        return response

    def start(self, login, invitation):
        self.login = login
        self.password = secrets.token_urlsafe(32)
        self.activation = {"login":login,"invitation":invitation,"password":self.password}
        result = checked(self.post("activate",self.activation),200)
        self.codes = Authenticator(result)

    def confirm(self):
        checked(self.post("confirm",{"code":self.codes[0]}),200)

    def signin(self, code, **changes):
        return self.post("login",{"login":self.login,"password":self.password,"code":code}|changes)

    def token(self):
        return self.client.cookies[WORKFORCE_COOKIE].value


class WorkforceSessionTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(workforce_factor,"verification_time",lambda:Authenticator.now))
        self.login = "worker-"+uuid4().hex
        self.principal,self.token = invite(self.login)
        with fixture_db() as db:
            seller = insert(db,"seller",label="Demo",own_stock=False)
            self.grant = insert(db,"vendor_grant",principal_id=self.principal,seller_id=seller)
        self.enterContext(override_settings(**WORKFORCE_SETTINGS))
        self.a = Worker()

    def enrol(self):
        self.a.start(self.login,self.token)
        self.a.confirm()

    def test_enrolment_is_not_login_and_rotates(self):
        a = self.a
        fixed = secrets.token_urlsafe(32)
        a.client.cookies[WORKFORCE_COOKIE] = fixed
        csrf = a.csrf
        a.start(self.login,self.token)
        pending = a.token()
        self.assertTrue(pending!=fixed and csrf!=a.csrf)
        checked(a.get(),401)
        checked(a.get("/v1/vendor/offers"),401)
        checked(a.post("activate",a.activation),401)
        checked(a.signin(a.codes[0]),401)
        checked(a.post("confirm",{"code":secrets.token_urlsafe(24)}),401)
        a.confirm()
        self.assertTrue(a.token()!=pending)
        cookie = a.client.cookies[WORKFORCE_COOKIE]
        self.assertTrue(cookie["httponly"] and cookie["secure"])
        self.assertEqual((cookie["samesite"],cookie["path"],cookie["domain"]),("Strict","/",""))
        checked(a.get("/v1/vendor/offers"),200)
        b = Worker()
        for prior in (fixed,pending):
            b.client.cookies[WORKFORCE_COOKIE] = prior
            checked(b.get(),401)
        checked(a.signin(a.codes[0]),401)
        old = a.token()
        checked(a.signin(a.codes[1]),200)
        self.assertTrue(old!=a.token())
        b.client.cookies[WORKFORCE_COOKIE] = old
        checked(b.get(),401)
        checked(a.signin(a.codes[1]),401)
        self.assertEqual(checked(a.get(),200)["principalId"],str(self.principal))

    def test_passive_refresh_cannot_extend_idle_or_bypass_expiry(self):
        self.enrol()
        headers = {"HTTP_X_ODE_REFRESH": "passive"}
        def last_activity():
            with fixture_db() as db:
                return db.execute("SELECT seen_at FROM workforce_session WHERE principal_id=%s AND revoked_at IS NULL",
                                  (self.principal,)).fetchone()[0]
        initial = last_activity()
        checked(self.a.get("session", **headers), 200)
        checked(self.a.get("/v1/vendor/requests", **headers), 200)
        self.assertEqual(last_activity(), initial)
        with override_settings(WORKFORCE_IDLE=0):
            checked(self.a.get("/v1/vendor/requests", **headers), 401)

    def test_generic_denial_redaction_and_abuse_budget(self):
        self.enrol()
        a = self.a
        with self.assertLogs("django.request",level="WARNING") as events:
            for changes in ({"password":secrets.token_urlsafe(32)},{"login":"unregistered"}):
                response = a.signin(a.codes[1],**changes)
                self.assertEqual(checked(response,401),{"error":"authentication_failed"})
                self.assertIn("no-store",response["Cache-Control"])
        with fixture_db() as db:
            row = db.execute("""SELECT a.factor,a.password_hash,s.digest FROM workforce_account a
                JOIN workforce_session s USING(principal_id) WHERE a.principal_id=%s AND s.revoked_at IS NULL""",
                (self.principal,)).fetchone()
        for secret in (self.token,a.token(),a.password,a.codes[0],a.codes[1]):
            self.assertFalse(secret in str(events.output) or secret in str(row))
        with override_settings(WORKFORCE_ACCOUNT_LIMIT=4):
            checked(a.signin(secrets.token_urlsafe(24)),401)
            checked(a.signin(a.codes[1]),429)

    def test_missing_session_has_no_shared_account_budget(self):
        # Keep these bursts out of the shared loopback budget of other test cases.
        with transaction.atomic():
            other = Worker()
            for _ in range(10):
                self.a.client.cookies[WORKFORCE_COOKIE] = secrets.token_urlsafe(32)
                checked(self.a.post("confirm",{"code":"000000"}),401)
            checked(other.post("confirm",{"code":"000000"}),401)
            peer = str(uuid4())
            for _ in range(80):
                workforce.throttle(peer,None)
            with self.assertRaises(Denied) as limited:
                workforce.throttle(peer,None)
            self.assertEqual(limited.exception.status,429)
            for _ in range(10):
                workforce.throttle("another-peer","no-session")
            with self.assertRaises(Denied) as account:
                workforce.throttle("third-peer","no-session")
            self.assertEqual(account.exception.status,429)
            transaction.set_rollback(True)

    def test_transport_csrf_and_no_fixture_fallback(self):
        self.enrol()
        a = self.a
        checked(a.post("logout",{},csrf=False),403)
        checked(a.post("logout",{},origin="https://other.invalid"),403)
        checked(a.post("logout",{},origin=None),403)
        checked(a.get(HTTP_AUTHORIZATION="not-supported"),401)
        self.assertEqual(a.get("/v1/carts").status_code,404)
        self.assertEqual(a.get("/v1/auth/csrf").status_code,404)
        checked(a.get("/v1/vendor/offers",**{"ode.staff_actor":object()}),401)
        checked(a.get("board"),403)
        self.assertEqual(checked(a.get(),200)["roles"],["vendor"])
        shell = a.get("/")
        self.assertEqual(shell.status_code,200)
        self.assertIn("no-store",shell["Cache-Control"])
        self.assertIn("frame-ancestors 'none'",shell["Content-Security-Policy"])
        self.assertIn("style-src 'self'",shell["Content-Security-Policy"])
        self.assertNotIn("unsafe-inline",shell["Content-Security-Policy"])
        checked(a.post("login",{"login":self.login,"password":a.password,"code":a.codes[1],"role":"manager"}),400)
        b = Worker()
        b.client.cookies[COOKIE] = a.token()
        checked(b.get("/v1/vendor/offers",HTTP_ODE_STAFF_ACTOR=str(self.principal)),401)
        for flags in ({"ODE_DISPOSABLE":False},{"M2_ALLOW_SYNTHETIC_STAFF":True},
                      {"ODE_BROWSER_DEMO":True},{"WORKFORCE_WEB":False},{"M1_ALLOW_SYNTHETIC_ACTOR":True}):
            with override_settings(**flags):
                checked(a.get(),404)
        checked(a.get(),200)

    def test_logout_all_and_expiry(self):
        self.enrol()
        a,b = self.a,Worker()
        b.login,b.password = a.login,a.password
        checked(b.signin(a.codes[1]),200)
        old = b.token()
        checked(b.post("logout",{}),200)
        b.client.cookies[WORKFORCE_COOKIE] = old
        checked(b.get(),401)
        checked(a.get(),200)
        checked(b.signin(a.codes[2]),200)
        checked(a.post("logout-all",{}),200)
        checked(b.get(),401)
        checked(a.get(),401)
        checked(a.signin(a.codes[3]),200)
        now = timezone.now()
        with patch("m1.workforce.timezone.now",return_value=now+timedelta(seconds=901)):
            checked(a.get(),401)
        checked(a.signin(a.codes[4]),200)
        with override_settings(WORKFORCE_IDLE=40000), patch("m1.workforce.timezone.now",return_value=now+timedelta(hours=9)):
            checked(a.get(),401)

    def test_password_policy_precedes_totp_after_session_check(self):
        self.enrol()
        a = self.a
        data = {"password":a.password,"code":a.codes[1],"newPassword":"short"}
        with patch.object(workforce_factor,"verify") as verify:
            checked(Worker().post("change-password",data),401)
            checked(a.post("change-password",data),400)
            verify.assert_not_called()
        checked(a.post("change-password",data | {"newPassword":secrets.token_urlsafe(32)}),200)
        checked(a.get(),401)

    def test_factor_replacement_and_password_change(self):
        self.enrol()
        a,b = self.a,Worker()
        b.login,b.password = a.login,a.password
        checked(b.signin(a.codes[1]),200)
        checked(a.post("replace-factor",{"password":a.password,"code":a.codes[1]}),401)
        result = checked(a.post("replace-factor",{"password":a.password,"code":a.codes[2]}),200)
        new = Authenticator(result)
        checked(b.post("confirm-replacement",{"code":new[0]}),401)
        checked(a.post("confirm-replacement",{"code":new[0]}),200)
        checked(b.get(),401)
        checked(a.signin(a.codes[3]),401)
        password = secrets.token_urlsafe(32)
        checked(a.post("change-password",{"password":a.password,"newPassword":password,"code":new[1]}),200)
        checked(a.get(),401)
        checked(a.signin(new[2]),401)
        checked(a.signin(new[2],password=password),429)
        with patch("m1.workforce.timezone.now",return_value=timezone.now()+timedelta(minutes=6)):
            checked(a.signin(new[2],password=password),200)

    def test_security_changes_and_disabled_principal(self):
        self.enrol()
        a = self.a
        with fixture_db() as db:
            db.execute("UPDATE principal SET enabled=false WHERE id=%s",(self.principal,))
        checked(a.get(),401)
        checked(a.signin(a.codes[1]),401)
        with fixture_db() as db:
            db.execute("UPDATE principal SET enabled=true WHERE id=%s",(self.principal,))
        checked(a.get(),401)
        checked(a.signin(a.codes[1]),200)
        with fixture_db() as db:
            db.execute("UPDATE vendor_grant SET ended_at=now() WHERE id=%s",(self.grant,))
        checked(a.get(),401)
        checked(a.signin(a.codes[2]),401)

    def test_pending_expiry_key_separation_and_binding(self):
        a = self.a
        a.start(self.login,self.token)
        with patch("m1.workforce.timezone.now",return_value=timezone.now()+timedelta(minutes=11)):
            checked(a.post("confirm",{"code":a.codes[0]}),401)
        with override_settings(WORKFORCE_KEYS=None):
            checked(a.post("confirm",{"code":a.codes[0]}),503)
        with fixture_db() as db:
            sealed = db.execute("SELECT pending_factor FROM workforce_session WHERE principal_id=%s",
                                (self.principal,)).fetchone()[0]
        with self.assertRaises(Denied):
            workforce_factor.open_secret(uuid4(),sealed)
        with self.assertRaises(Denied):
            workforce_factor.open_secret(self.principal,sealed[:-1]+bytes([sealed[-1]^1]))
        a.confirm()

    def test_concurrent_same_factor_and_session_role_addition(self):
        self.enrol()
        a,b = self.a,Worker()
        b.login,b.password = a.login,a.password
        def signin(client):
            return client.signin(a.codes[1])
        first,second = observe_overlap(self,workforce,"by_name",lambda:signin(a),lambda:signin(b))
        checked(first,200)
        checked(second,401)
        checked(b.get(),401)
        with fixture_db() as db:
            seller = insert(db,"seller",label="Second shop",own_stock=False)
            insert(db,"vendor_grant",principal_id=self.principal,seller_id=seller)
        checked(a.get(),401)

    def test_withdrawal_waits_for_sensitive_request_and_denies_retry(self):
        self.enrol()
        with fixture_db() as db:
            seller = db.execute("SELECT seller_id FROM vendor_grant WHERE id=%s",(self.grant,)).fetchone()[0]
            sku = insert(db,"sku",product_id=insert(db,"product",label="Sample"),requires_expiry=False,pack="one")
            offer = insert(db,"offer",seller_id=seller,sku_id=sku,unit_paise=5000,eligible=True)
        def report():
            return self.a.post(f"/v1/vendor/offers/{offer}/availability",{"expectedVersion":0,"indicativeQuantity":3},
                               method="PUT",HTTP_IDEMPOTENCY_KEY="physical-count")
        def withdraw():
            with fixture_db() as db:
                db.execute("UPDATE vendor_grant SET ended_at=now() WHERE id=%s",(self.grant,))
        written,_ = observe_overlap(self,vendor,"locked_offer",report,withdraw)
        checked(written,200)
        checked(report(),401)
        with fixture_db() as db:
            self.assertEqual(db.execute("SELECT quantity FROM vendor_availability_event WHERE offer_id=%s",
                                        (offer,)).fetchall(),[(3,)])

    def test_actual_counter_expiry_and_drift(self):
        self.enrol()
        auth = self.a.codes.auth
        now = self.a.codes.start+timedelta(minutes=3)
        Authenticator.now = now
        checked(self.a.signin(auth.at(now,counter_offset=-2)),401)
        checked(self.a.signin(auth.at(now,counter_offset=2)),401)
        checked(self.a.signin(auth.at(now,counter_offset=-1)),200)
        checked(self.a.signin(auth.at(now)),200)
        future = auth.at(now,counter_offset=1)
        checked(self.a.signin(future),200)
        Authenticator.now += timedelta(seconds=30)
        checked(self.a.signin(future),401)
        with fixture_db() as db:
            self.assertEqual(db.execute("SELECT last_step FROM workforce_account WHERE principal_id=%s",
                                        (self.principal,)).fetchone()[0],auth.timecode(Authenticator.now))

    def test_concurrent_activation_and_missing_keys(self):
        a,b = self.a,Worker()
        data = {"login":self.login,"invitation":self.token,"password":secrets.token_urlsafe(32)}
        with override_settings(WORKFORCE_KEYS=None):
            checked(a.post("activate",data),503)
        winner,loser = observe_overlap(self,workforce,"by_name",lambda:a.post("activate",data),
                                       lambda:b.post("activate",data))
        a.codes = Authenticator(checked(winner,200))
        checked(loser,401)
        a.confirm()
        data = {"login":self.login,"password":data["password"],"code":a.codes[1]}
        with override_settings(WORKFORCE_KEYS=None):
            checked(b.post("login",data),503)
        checked(b.post("login",data),200)

    def test_replacement_expiry_preserves_original(self):
        self.enrol()
        a = self.a
        new = Authenticator(checked(a.post("replace-factor",{"password":a.password,"code":a.codes[1]}),200))
        with patch("m1.workforce.timezone.now",return_value=timezone.now()+timedelta(seconds=601)):
            checked(a.post("confirm-replacement",{"code":new[0]}),401)
        checked(a.signin(a.codes[2]),200)

    def test_explicit_legacy_migration_preserves_last_code_until_success(self):
        from django.contrib.auth.hashers import make_password
        password = secrets.token_urlsafe(32)
        codes = [secrets.token_urlsafe(24) for _ in range(32)]
        key,nonce = secrets.token_bytes(32),secrets.token_bytes(12)
        cipher = AES.new(key,AES.MODE_GCM,nonce=nonce)
        cipher.update(workforce_factor.LEGACY+self.principal.bytes)
        body,tag = cipher.encrypt_and_digest(json.dumps([hashlib.sha256(c.encode()).hexdigest() for c in codes]).encode())
        old = workforce_factor.LEGACY+nonce+tag+body
        with fixture_db() as db:
            db.execute("""UPDATE workforce_account SET invitation=NULL,invite_until=NULL,password_hash=%s,
                factor=%s,last_step=30 WHERE principal_id=%s""",(make_password(password),old,self.principal))
        a = self.a
        a.login,a.password = self.login,password
        with override_settings(WORKFORCE_FACTOR_KEY=key.hex()):
            checked(a.signin(codes[-1]),401)
            auth = Authenticator(checked(a.post("migrate-factor",{"login":self.login,"password":password}),200))
            checked(a.get(),401)
            checked(a.post("confirm",{"code":auth[0]}),401)
            fields = {"password":password,"code":auth[0],"legacyCode":codes[-2]}
            checked(a.post("confirm-migration",fields),401)
            fields["legacyCode"] = codes[-1]
            checked(a.post("confirm-migration",fields),200)
            checked(a.post("confirm-migration",fields),401)
            checked(a.signin(codes[-1]),401)
        checked(a.signin(auth[1]),200)

    def test_rotation_old_read_new_write_and_unknown_keys(self):
        old,new = secrets.token_hex(32),secrets.token_hex(32)
        with override_settings(WORKFORCE_KEYS=json.dumps({"old":old}),WORKFORCE_ACTIVE="old"):
            self.enrol()
        with override_settings(WORKFORCE_KEYS=json.dumps({"old":old,"new":new}),WORKFORCE_ACTIVE="new"):
            checked(self.a.signin(self.a.codes[1]),200)
            setup = checked(self.a.post("replace-factor",{"password":self.a.password,"code":self.a.codes[2]}),200)
            fresh = Authenticator(setup)
            checked(self.a.post("confirm-replacement",{"code":fresh[0]}),200)
        for missing in ({"old":old},{"new":old}):
            with override_settings(WORKFORCE_KEYS=json.dumps(missing)):
                checked(self.a.signin(fresh[1]),503)
        with override_settings(WORKFORCE_KEYS=json.dumps({"new":new}),WORKFORCE_ACTIVE="new"):
            checked(self.a.signin(fresh[1]),200)

    def test_site_and_zone_manager_isolation(self):
        from .fixture import Basket
        local,foreign = Basket(),Basket()
        with fixture_db() as db:
            sibling = insert(db,"site",seller_id=local.seller,zone_id=local.zone)
            grant = insert(db,"staff_grant",principal_id=self.principal,zone_id=local.zone,site_id=sibling,role="manager")
        with override_settings(WORKFORCE_WEB=False,M1_ALLOW_SYNTHETIC_ACTOR=True,ROOT_URLCONF="m1.urls",MIDDLEWARE=[],
                               ALLOWED_HOSTS=["testserver"]):
            local_id,foreign_id = [checked(b.post(),201)["orderId"] for b in (local,foreign)]
        self.enrol()
        base = "/v1/staff/packing/orders/"
        checked(self.a.get(base+local_id),404)
        self.assertEqual(checked(self.a.get("board"),200)["orders"],[])
        report = "/v1/staff/delivery/daily-cod"
        self.assertEqual(checked(self.a.get(report),200)["orders"],[])
        with fixture_db() as db:
            db.execute("UPDATE staff_grant SET site_id=NULL WHERE id=%s",(grant,))
        checked(self.a.get(),401)
        checked(self.a.get(report),401)
        checked(self.a.signin(self.a.codes[1]),200)
        checked(self.a.get(base+local_id),200)
        checked(self.a.get(base+foreign_id),404)
        board = checked(self.a.get("board"),200)["orders"]
        self.assertEqual([row["orderId"] for row in board],[local_id])
        self.assertEqual([row["orderId"] for row in checked(self.a.get(report),200)["orders"]],[local_id])
        self.assertFalse({"contact","address","proofId","customerId"} & board[0].keys())
