"""Disposable workforce request and SQL boundaries. Never print a credential on failure."""
from datetime import timedelta
import json
import secrets
import unittest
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


AUTH = "/v1/workforce/"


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
        self.codes = result["lookupCodes"]

    def confirm(self):
        checked(self.post("confirm",{"code":self.codes[0]}),200)

    def signin(self, code, **changes):
        return self.post("login",{"login":self.login,"password":self.password,"code":code}|changes)

    def token(self):
        return self.client.cookies[WORKFORCE_COOKIE].value


class WorkforceSessionTests(unittest.TestCase):
    def setUp(self):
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

    def test_factor_replacement_and_password_change(self):
        self.enrol()
        a,b = self.a,Worker()
        b.login,b.password = a.login,a.password
        checked(b.signin(a.codes[1]),200)
        checked(a.post("replace-factor",{"password":a.password,"code":a.codes[1]}),401)
        result = checked(a.post("replace-factor",{"password":a.password,"code":a.codes[2]}),200)
        new = result["lookupCodes"]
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
        with override_settings(WORKFORCE_FACTOR_KEY=None):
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
