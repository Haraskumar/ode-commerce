"""Owner-only commands on a provisioning connection unavailable to the HTTP worker."""
from contextlib import contextmanager
from datetime import timedelta
import re
from uuid import UUID

from django.conf import settings
from django.db import DatabaseError, connections, transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from . import workforce
from .checkout import Denied, first

REASONS = {"bootstrap":"initial_owner", "create":"onboarding", "reinvite":"unused_invitation",
           "grant":"scope_assignment", "revoke":"scope_withdrawal", "suspend":"access_suspension"}
HOLDS = {"hold-factor":"lost_factor","hold-password":"forgotten_password"}
COMMANDS = set(REASONS) | set(HOLDS) | {"status"}


def require_console():
    if (not (settings.ODE_DISPOSABLE or getattr(settings, "ODE_LOCAL_OWNER", False))
            or settings.ODE_BROWSER_DEMO or settings.WORKFORCE_WEB
            or "provision" not in connections):
        raise Denied(403,"provisioning_unavailable")


def event(cur, actor, target, action, grant=None, role=None, scope=None):
    cur.execute("""INSERT INTO workforce_admin_event
        (actor_id,target_id,action,reason,grant_id,role,scope_id) VALUES (%s,%s,%s,%s,%s,%s,%s)""",
        (actor,target,action,REASONS[action],grant,role,scope))


@sensitive_variables()
def invitation_fields(invitation):
    # Local console accepts a fresh password-manager-generated token via hidden input only.
    if (not isinstance(invitation,str) or not re.fullmatch(r"[A-Za-z0-9_-]{43,128}",invitation)
            or len(set(invitation))<16):
        raise ValueError("invalid invitation")
    return workforce.digest(invitation),timezone.now()+timedelta(seconds=settings.WORKFORCE_INVITE)


def create(cur, login, invitation, *, owner=False):
    verifier,until = invitation_fields(invitation)
    principal = first(cur,"INSERT INTO principal(enabled) VALUES (true) RETURNING id")["id"]
    cur.execute("""INSERT INTO workforce_account(principal_id,login,is_owner,invitation,invite_until)
                   VALUES (%s,%s,%s,%s,%s)""",(principal,login,owner,verifier,until))
    return principal


def bootstrap(login: str, invitation: str) -> UUID:
    require_console()
    with transaction.atomic(using="provision"), connections["provision"].cursor() as cur:
        cur.execute("SELECT pg_advisory_xact_lock(hashtextextended('workforce-owner',0))")
        if first(cur,"SELECT 1 FROM workforce_account WHERE is_owner"):
            raise Denied(403,"already_bootstrapped")
        principal = create(cur,workforce.login_name(login),invitation,owner=True)
        event(cur,principal,principal,"bootstrap")
        return principal


def change_grant(cur, actor, target, action, role, scope):
    if role not in ("vendor","rider","manager","manager-zone") or not isinstance(scope,UUID):
        raise ValueError("expected role and scope UUID")
    if getattr(settings, "ODE_LOCAL_OWNER", False) or getattr(settings, "ODE_OWNER_SITE", None):
        from .provision import check_grant
        if check_grant(cur, target, action, role, scope):
            return  # A repeated live grant must not revoke sessions or duplicate the audit.
    if role=="vendor":
        if action=="grant":
            row = first(cur,"""INSERT INTO vendor_grant(principal_id,seller_id)
                SELECT %s,id FROM seller WHERE id=%s AND NOT own_stock RETURNING id""",(target,scope))
        else:
            row = first(cur,"""UPDATE vendor_grant SET ended_at=clock_timestamp()
                WHERE principal_id=%s AND seller_id=%s AND ended_at IS NULL RETURNING id""",(target,scope))
    else:
        zone_wide = role=="manager-zone"
        staff_role = "manager" if zone_wide else role
        if action=="grant":
            source = ("SELECT id AS zone_id,NULL::uuid AS site_id FROM zone WHERE id=%s AND active" if zone_wide
                      else "SELECT t.zone_id,t.id AS site_id FROM site t JOIN zone z ON z.id=t.zone_id "
                           "JOIN seller s ON s.id=t.seller_id WHERE t.id=%s AND z.active AND s.own_stock")
            row = first(cur,f"""INSERT INTO staff_grant(principal_id,role,zone_id,site_id)
                SELECT %s,%s,zone_id,site_id FROM ({source}) area RETURNING id""",(target,staff_role,scope))
        else:
            match = "site_id IS NULL AND zone_id=%s" if zone_wide else "site_id=%s"
            row = first(cur,f"""UPDATE staff_grant SET ended_at=clock_timestamp()
                WHERE principal_id=%s AND role=%s AND ended_at IS NULL AND {match} RETURNING id""",
                (target,staff_role,scope))
    if not row:
        raise Denied(409,"invalid_scope")
    event(cur,actor,target,action,row["id"],role,scope)


@sensitive_variables()
def manage(owner: str, password: str, code: str, action: str, login: str, *,
           invitation=None, role=None, scope=None) -> UUID | dict:
    require_console()
    owner,login = workforce.login_name(owner),workforce.login_name(login)
    if action not in COMMANDS or action=="bootstrap" or owner==login:
        raise Denied(403,"not_permitted")
    with owner_action(owner, password, code) as (cur, actor):
        return apply_change(cur,actor,action,login,invitation,role,scope)


@contextmanager
@sensitive_variables()
def owner_action(owner: str, password: str, code: str):
    """One authenticated, audited command per proof, including provisioning services."""
    require_console()
    owner = workforce.login_name(owner)
    # A burst of failed public sign-ins must not prevent an owner revoking access.
    workforce.throttle("console","console:"+owner,using="provision")
    with transaction.atomic(using="provision"), connections["provision"].cursor() as cur:
        account = workforce.by_name(cur,owner)
        workforce.verify_credentials(cur,account,password,code)
        # Spend a valid proof even if the requested scope change is rejected.
        # Only the administrative mutation and its audit roll back together.
        try:
            with transaction.atomic(using="provision"):
                if not account["is_owner"]:
                    raise Denied(403,"owner_required")
                yield cur, account["principal_id"]
                return
        except (Denied,ValueError,DatabaseError) as exc:
            failure = exc
    raise failure


@sensitive_variables()
def apply_change(cur, actor, action, login, invitation, role, scope):
    if action=="status":
        state = first(cur,"""SELECT a.principal_id,a.suspended,p.enabled,r.id AS request_id,
            r.status,r.reason,r.requested_at FROM workforce_account a JOIN principal p ON p.id=a.principal_id
            LEFT JOIN workforce_recovery r ON r.target_id=a.principal_id WHERE a.login=%s AND NOT a.is_owner""",(login,))
        if not state:
            raise Denied(404,"not_found")
        return state
    if action=="create":
        target = create(cur,login,invitation)
    else:
        subject = workforce.by_name(cur,login)
        if not subject or subject["is_owner"]:
            raise Denied(403,"not_permitted")
        target = subject["principal_id"]
        if action in ("grant","revoke"):
            change_grant(cur,actor,target,action,role,scope)
            return target
        if action=="reinvite":
            if subject["factor"]:
                raise Denied(403,"recovery_not_supported")
            verifier,until = invitation_fields(invitation)
            cur.execute("""UPDATE workforce_account SET invitation=%s,invite_until=%s,password_hash=NULL
                           WHERE principal_id=%s""",(verifier,until,target))
        elif action=="suspend" or action in HOLDS:
            cur.execute("""UPDATE workforce_account SET suspended=true,invitation=NULL,invite_until=NULL
                           WHERE principal_id=%s""",(target,))
            # An account with no login must also cease to be an eligible assignment target.
            for table in ("staff_grant","vendor_grant"):
                cur.execute(f"UPDATE {table} SET ended_at=clock_timestamp() WHERE principal_id=%s AND ended_at IS NULL",
                            (target,))
            if action in HOLDS:
                cur.execute("INSERT INTO workforce_recovery(actor_id,target_id,reason) VALUES (%s,%s,%s)",
                            (actor,target,HOLDS[action]))
                action = "suspend"
    event(cur,actor,target,action)
    return target
