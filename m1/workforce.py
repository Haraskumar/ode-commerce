"""Local workforce credentials. No customer identity, fixture actor or caller-supplied scope."""
import hashlib
import re
import secrets
from datetime import timedelta
from functools import cache
from uuid import UUID

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth.password_validation import (
    CommonPasswordValidator, MinimumLengthValidator, NumericPasswordValidator, validate_password,
)
from django.core.exceptions import ValidationError
from django.db import connections, transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from . import workforce_factor
from .checkout import Denied, first


def login_name(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z][a-zA-Z0-9._-]{2,63}", value):
        raise ValueError("invalid account name")
    return value.lower()


def rejected() -> Denied:
    return Denied(401, "authentication_failed")


def digest(value: str) -> str:
    # Only high-entropy, independently generated opaque tokens use this digest.
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


@cache
def validators():
    return [MinimumLengthValidator(15), CommonPasswordValidator(), NumericPasswordValidator()]


@sensitive_variables()
def check_password_policy(password: str, login: str) -> None:
    if (not isinstance(password, str) or len(password)>128 or not password.strip()
            or login in password.casefold() or "\x00" in password):
        raise Denied(400, "invalid_password")
    try:
        validate_password(password, password_validators=validators())
    except ValidationError:
        raise Denied(400, "invalid_password") from None


def throttle(source: str, subject: str | None, *, using="default") -> None:
    """Charge before authentication in a separate transaction, even on failure."""
    if not source or subject=="":
        raise rejected()
    now = timezone.now()
    cutoff = now - timedelta(seconds=settings.WORKFORCE_WINDOW)
    limited = False
    with transaction.atomic(using=using), connections[using].cursor() as cur:
        budgets = [("all",settings.WORKFORCE_GLOBAL_LIMIT),("peer:"+source,settings.WORKFORCE_PEER_LIMIT)]
        # No account for an absent/invalid session. Never allocate buckets from untrusted cookies.
        if subject is not None:
            budgets.append(("account:"+subject,settings.WORKFORCE_ACCOUNT_LIMIT))
        for scope, limit in budgets:
            cur.execute("""INSERT INTO workforce_budget(bucket,started_at,attempts) VALUES (%s,%s,1)
                ON CONFLICT(bucket) DO UPDATE SET
                  attempts=CASE WHEN workforce_budget.started_at<=%s THEN 1 ELSE workforce_budget.attempts+1 END,
                  started_at=CASE WHEN workforce_budget.started_at<=%s THEN excluded.started_at
                                  ELSE workforce_budget.started_at END
                WHERE workforce_budget.started_at<=%s OR workforce_budget.attempts<%s""",
                (digest(using+":"+scope),now,cutoff,cutoff,cutoff,limit))
            if not cur.rowcount:
                limited = True
                break
    if limited:
        raise Denied(429, "try_later")


def lock_account(cur, principal: UUID):
    if not first(cur,"SELECT workforce_enabled(%s) AS enabled",(principal,))["enabled"]:
        return None
    return first(cur,"""SELECT * FROM workforce_account
        WHERE principal_id=%s AND NOT suspended FOR UPDATE""",(principal,))


def by_name(cur, login: str):
    match = first(cur,"SELECT principal_id FROM workforce_account WHERE login=%s",(login,))
    return lock_account(cur,match["principal_id"]) if match else None


@sensitive_variables()
def verify_password(account, password: str) -> None:
    if not isinstance(password,str) or not 1<=len(password)<=128:
        raise rejected()
    # Django runs a dummy default hash for unknown, suspended and not-yet-activated accounts.
    if not check_password(password, (account and account["password_hash"]) or "!"):
        raise rejected()


@sensitive_variables()
def activate(cur, login: str, invitation: str, password: str):
    account = by_name(cur,login)
    if (not account or not account["invitation"] or not isinstance(invitation,str)
            or not secrets.compare_digest(account["invitation"],digest(invitation))
            or account["invite_until"]<=timezone.now()):
        raise rejected()
    check_password_policy(password,login)
    encoded = make_password(password)
    cur.execute("""UPDATE workforce_account SET invitation=NULL,invite_until=NULL,password_hash=%s
                   WHERE principal_id=%s""",(encoded,account["principal_id"]))
    return account["principal_id"]


def record(cur, principal: UUID, action: str) -> None:
    cur.execute("INSERT INTO workforce_security_event(principal_id,action) VALUES (%s,%s)",(principal,action))


def revoke(cur, token: str) -> None:
    cur.execute("""UPDATE workforce_session SET revoked_at=clock_timestamp(),pending_factor=NULL,pending_until=NULL
                   WHERE digest=%s AND revoked_at IS NULL""",(digest(token),))


@sensitive_variables()
def issue(cur, principal: UUID, previous: str, pending=None) -> str:
    revoke(cur,previous)
    now = timezone.now()
    duration = settings.WORKFORCE_ENROL if pending else settings.WORKFORCE_ABSOLUTE
    until = now + timedelta(seconds=duration)
    token = secrets.token_urlsafe(32)
    cur.execute("""INSERT INTO workforce_session
        (digest,principal_id,enrolling,issued_at,seen_at,expires_at,pending_factor,pending_until)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
        (digest(token),principal,pending is not None,now,now,until,pending,until if pending else None))
    return token


@sensitive_variables()
def resolve(cur, token: str, *, enrolling=False, passive=False):
    key = digest(token)
    parent = first(cur,"SELECT principal_id FROM workforce_session WHERE digest=%s AND revoked_at IS NULL",(key,))
    account = lock_account(cur,parent["principal_id"]) if parent else None
    if account is None or (not enrolling and not account["factor"]):
        raise rejected()
    session = first(cur,"""SELECT * FROM workforce_session WHERE digest=%s AND principal_id=%s
        AND enrolling=%s AND revoked_at IS NULL FOR UPDATE""",(key,account["principal_id"],enrolling))
    now = timezone.now()
    if (not session or now>=session["expires_at"] or now<session["seen_at"]
            or now-session["seen_at"]>=timedelta(seconds=settings.WORKFORCE_IDLE)):
        raise rejected()
    # Foreground queue refreshes must not keep an unattended console signed in.
    if not passive:
        cur.execute("UPDATE workforce_session SET seen_at=%s WHERE digest=%s",(now,key))
    return account,session


def authorized_operator(cur, account) -> bool:
    if account["is_owner"]:
        return True
    actor = account["principal_id"]
    return first(cur,"""SELECT EXISTS(SELECT FROM m4_vendor_scope(%s))
        OR EXISTS(SELECT FROM m2_live_grants(%s,'manager'))
        OR EXISTS(SELECT FROM m2_live_grants(%s,'rider')) AS allowed""",(actor,actor,actor))["allowed"]


@sensitive_variables()
def verify_credentials(cur, account, password: str, code: str) -> None:
    verify_password(account,password)
    if not account["factor"]:
        raise rejected()
    principal = account["principal_id"]
    # Account row held through verification and commit, including owner commands.
    step = workforce_factor.verify(principal,account["factor"],code,account["last_step"])
    cur.execute("UPDATE workforce_account SET last_step=%s WHERE principal_id=%s",(step,principal))


@sensitive_variables()
def authenticate(cur, operation: str, data: dict, token: str):
    if operation=="activate":
        login = data["login"]
        principal = activate(cur,login,data["invitation"],data["password"])
        sealed,provisioning = workforce_factor.enrol(principal,login)
        record(cur,principal,"activation")
        return provisioning,issue(cur,principal,token,sealed)
    if operation=="migrate-factor":
        account = by_name(cur,data["login"])
        verify_password(account,data["password"])
        if not workforce_factor.legacy(account["factor"]):
            raise rejected()
        # Only a new, untrusted candidate is returned. Never spend the last
        # possession code until the new authenticator has proved it works.
        principal = account["principal_id"]
        sealed,provisioning = workforce_factor.enrol(principal,account["login"])
        record(cur,principal,"replace_start")
        return provisioning,issue(cur,principal,token,sealed)
    if operation=="login":
        account = by_name(cur,data["login"])
        verify_credentials(cur,account,data["password"],data["code"])
        if not authorized_operator(cur,account):
            raise rejected()
        principal = account["principal_id"]
        record(cur,principal,"login")
        return {"authenticated":True},issue(cur,principal,token)
    if operation=="logout":
        prior = first(cur,"""SELECT principal_id FROM workforce_session
                             WHERE digest=%s AND revoked_at IS NULL""",(digest(token),))
        if prior:
            revoke(cur,token)
            record(cur,prior["principal_id"],"logout")
        return {"authenticated":False},""

    account,session = resolve(cur,token,enrolling=operation in ("confirm","confirm-migration"))
    principal = account["principal_id"]
    if operation=="logout-all":
        cur.execute("""UPDATE workforce_session SET revoked_at=clock_timestamp(),pending_factor=NULL,pending_until=NULL
                       WHERE principal_id=%s AND revoked_at IS NULL""",(principal,))
        record(cur,principal,"logout_all")
        return {"authenticated":False},""
    if operation in ("confirm","confirm-replacement","confirm-migration"):
        if operation=="confirm-migration":
            verify_password(account,data["password"])
            workforce_factor.prove_legacy(account,data["legacyCode"])
        elif operation=="confirm" and account["factor"] is not None:
            raise rejected()
        pending = session["pending_factor"]
        if not pending or session["pending_until"]<=timezone.now():
            raise rejected()
        step = workforce_factor.verify(principal,pending,data["code"],None)
        # The security-change trigger invalidates every prior session, including this one.
        cur.execute("UPDATE workforce_account SET factor=%s,last_step=%s WHERE principal_id=%s",
                    (pending,step,principal))
        record(cur,principal,"confirmation" if operation=="confirm" else "replace_confirm")
        return {"authenticated":True},issue(cur,principal,token)
    if operation=="change-password":
        check_password_policy(data["newPassword"],account["login"])
        if data["newPassword"]==data["password"]:
            raise Denied(400,"invalid_password")
    verify_credentials(cur,account,data["password"],data["code"])
    if operation=="change-password":
        encoded = make_password(data["newPassword"])
        cur.execute("UPDATE workforce_account SET password_hash=%s WHERE principal_id=%s",(encoded,principal))
        record(cur,principal,"password_change")
        return {"authenticated":False},""
    if operation=="replace-factor":
        sealed,provisioning = workforce_factor.enrol(principal,account["login"])
        until = timezone.now()+timedelta(seconds=settings.WORKFORCE_ENROL)
        cur.execute("UPDATE workforce_session SET pending_factor=%s,pending_until=%s WHERE digest=%s",
                    (sealed,until,session["digest"]))
        record(cur,principal,"replace_start")
        return provisioning,None
    raise rejected()
