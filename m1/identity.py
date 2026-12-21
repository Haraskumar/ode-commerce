"""Customer-login domain commands for a disposable DB. No network delivery adapter."""
from dataclasses import dataclass
from datetime import timedelta
import hashlib
import hmac
import re
import secrets
from threading import Lock
from time import monotonic
from typing import Protocol
from uuid import UUID, uuid4

from django.conf import settings
from django.db import connection, transaction

from .checkout import Denied, first

LOGIN = "customer_login"


def local_enabled():
    if not getattr(settings, "LOCAL_LOGIN_KEY", None):
        return False
    mode = getattr(settings, "CUSTOMER_AUTH_MODE", None)
    if getattr(settings, "ODE_REHEARSAL", False):
        return (not settings.ODE_DISPOSABLE and mode=="rehearsal_pipe" and not settings.ODE_DISPLAY_TEST_CODE
                and isinstance(getattr(settings, "LOGIN_DELIVERY", None), HarnessDelivery))
    return getattr(settings, "ODE_DISPOSABLE", False) and mode=="local_test"


def require_local():
    if not local_enabled():
        raise Denied(404, "not_found")


def keyed(label, value):
    key = settings.LOCAL_LOGIN_KEY
    if label.startswith("delivery-"):
        key = getattr(settings, "DELIVERY_SECRET", key)
    return hmac.new(key.encode(), f"{label}:{value}".encode(), hashlib.sha256).hexdigest()


class CodeDelivery(Protocol):
    def send(self, phone: str, challenge: UUID, code: str) -> None: ...


class LocalMailbox:
    """Private test-channel simulator for fictional numbers; never exposed by a view."""
    def __init__(self):
        self._messages = {}

    def send(self, phone, challenge, code):
        require_local()
        if not re.fullmatch(r"\+120255501[0-9]{2}", phone):
            raise ValueError("not a fixture destination")
        self._messages[phone] = (challenge, code)

    def take(self, phone, challenge):
        require_local()
        generation, code = self._messages[phone]
        if generation != UUID(str(challenge)):
            raise KeyError("superseded test message")
        del self._messages[phone]
        return code


class HarnessDelivery:
    """Only the supervising test harness can collect a message, once. Never an HTTP view."""
    def __init__(self):
        self.lock = Lock()
        self.pending = {}

    def send(self, phone, challenge, code):
        require_local()
        if self is not settings.LOGIN_DELIVERY or not settings.ODE_REHEARSAL:
            raise ValueError("wrong harness")
        with self.lock:
            self.pending[phone] = (monotonic()+settings.LOGIN_CODE_SECONDS, str(challenge), code)

    def take(self, phone):
        with self.lock:
            message = self.pending.pop(phone, None)
            if message and message[0] > monotonic():
                return message[1:]
        return None


mailbox = LocalMailbox()


def count_send(cur, bucket, now, limit):
    cutoff = now - timedelta(seconds=settings.LOGIN_WINDOW_SECONDS)
    cur.execute("""
        INSERT INTO login_budget(bucket,window_start,sends) VALUES (%s,%s,1)
        ON CONFLICT(bucket) DO UPDATE SET
          sends=CASE WHEN login_budget.window_start<= %s THEN 1 ELSE login_budget.sends+1 END,
          window_start=CASE WHEN login_budget.window_start<= %s THEN excluded.window_start
                            ELSE login_budget.window_start END
        WHERE login_budget.window_start<= %s OR login_budget.sends<%s
    """, (bucket, now, cutoff, cutoff, cutoff, limit))
    if not cur.rowcount:
        raise Denied(429, "try_later")


@transaction.atomic
def challenge(phone, purpose, origin, clock, delivery: CodeDelivery | None = None):
    require_local()
    if purpose != LOGIN or not isinstance(phone, str) or not re.fullmatch(r"\+120255501[0-9]{2}", phone):
        raise ValueError("invalid local login request")
    if not isinstance(origin, str) or not origin.strip():
        raise ValueError("missing direct peer")
    lookup = keyed("customer-phone", phone)
    now = clock()
    with connection.cursor() as cur:
        # Same lock order across sends, with all counters rolled back on rejection.
        count_send(cur, "all", now, settings.LOGIN_GLOBAL_SENDS)
        count_send(cur, keyed("source", origin), now, settings.LOGIN_SOURCE_SENDS)
        count_send(cur, lookup, now, settings.LOGIN_PHONE_SENDS)
        challenge_id = uuid4()
        code = f"{secrets.randbelow(1_000_000):06d}"
        verifier = keyed(LOGIN, f"{challenge_id}:{code}")
        cur.execute("""
            INSERT INTO login_subject(phone_lookup,challenge_id,verifier,expires_at)
            VALUES (%s,%s,%s,%s) ON CONFLICT(phone_lookup) DO UPDATE SET
            challenge_id=excluded.challenge_id, verifier=excluded.verifier, expires_at=excluded.expires_at
        """, (lookup, challenge_id, verifier, now+timedelta(seconds=settings.LOGIN_CODE_SECONDS)))
    # No network calls in a transaction. A failed delivery leaves no session;
    # a fresh permitted send supersedes the undelivered generation.
    def deliver():
        try:
            if getattr(settings, "ODE_REHEARSAL", False):
                settings.LOGIN_DELIVERY.send(phone, challenge_id, code)
            else:
                (delivery if delivery is not None else mailbox).send(phone, challenge_id, code)
        except Exception:
            raise Denied(503, "verification_unavailable") from None
    transaction.on_commit(deliver)
    return {"challengeId": str(challenge_id), "purpose": LOGIN}


@dataclass(frozen=True, repr=False)
class SessionGrant:
    """Secret passed only to the selected session transport, never a JSON projection."""
    token: str


def consume_verified(cur, row, now, previous):
    """Under the subject lock, consume a correct code even for a disabled account."""
    cur.execute("UPDATE login_subject SET verifier=NULL,expires_at=NULL WHERE challenge_id=%s",
                (row["challenge_id"],))
    customer_id = row["customer_id"]
    if customer_id is None:
        principal = first(cur, "INSERT INTO principal(enabled) VALUES(true) RETURNING id")["id"]
        customer_id = first(cur, "INSERT INTO customer(principal_id) VALUES (%s) RETURNING id",
                            (principal,))["id"]
    else:
        enabled = first(cur, """SELECT p.enabled FROM customer c JOIN principal p ON p.id=c.principal_id
                                WHERE c.id=%s""", (customer_id,))
        if not enabled["enabled"]:
            return None

    cur.execute("""UPDATE login_subject SET customer_id=%s,failures=0,failure_window=NULL
                   WHERE challenge_id=%s""", (customer_id, row["challenge_id"]))
    if previous:
        revoke(cur, previous, now)
    token = secrets.token_urlsafe(32)
    cur.execute("""INSERT INTO customer_session(digest,customer_id,issued_at,expires_at)
                   VALUES (%s,%s,%s,%s)""",
                (keyed("session", token), customer_id, now,
                 now+timedelta(seconds=settings.LOGIN_SESSION_SECONDS)))
    return SessionGrant(token)


def verify(challenge_id, purpose, code, clock, previous=None):
    require_local()
    if purpose != LOGIN or not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}", code):
        raise Denied(401, "verification_failed")
    # Denials that record a guess or consume a disabled customer's correct code
    # must leave the transaction normally before returning the generic error.
    with transaction.atomic(), connection.cursor() as cur:
        row = first(cur, "SELECT * FROM login_subject WHERE challenge_id=%s AND purpose=%s FOR UPDATE",
                    (challenge_id, LOGIN))
        now = clock()
        if not row or not row["verifier"] or row["expires_at"] <= now or row["recovery_hold"]:
            raise Denied(401, "verification_failed")
        window = row["failure_window"]
        attempts = row["failures"]
        if window is None or window + timedelta(seconds=settings.LOGIN_WINDOW_SECONDS) <= now:
            attempts, window = 0, now
        if attempts >= settings.LOGIN_MAX_ATTEMPTS:
            raise Denied(401, "verification_failed")
        if hmac.compare_digest(row["verifier"], keyed(LOGIN, f"{challenge_id}:{code}")):
            grant = consume_verified(cur, row, now, previous)
            if grant is not None:
                return grant
        else:
            cur.execute("UPDATE login_subject SET failures=%s,failure_window=%s WHERE challenge_id=%s",
                        (attempts+1, window, challenge_id))
    raise Denied(401, "verification_failed")


def revoke(cur, token, now):
    cur.execute("UPDATE customer_session SET revoked_at=%s WHERE digest=%s AND revoked_at IS NULL",
                (now, keyed("session", token)))


def resolve_session(token, clock):
    require_local()
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        raise Denied(401, "unauthenticated")
    with connection.cursor() as cur:
        # Separate statements make lock order independent of the join plan. Do
        # not take checkout's exclusive customer lock before its idempotency key.
        digest = keyed("session", token)
        parent = first(cur, "SELECT * FROM m1_session_parent(%s)", (digest,))
        if not parent or not first(cur, """
            SELECT 1 FROM login_subject WHERE customer_id=%s AND NOT recovery_hold FOR SHARE
        """, (parent["customer_id"],)):
            raise Denied(401, "unauthenticated")
        session = first(cur, """
            SELECT expires_at FROM customer_session WHERE digest=%s AND customer_id=%s
              AND revoked_at IS NULL FOR SHARE
        """, (digest, parent["customer_id"]))
        if not session or session["expires_at"] <= clock():
            raise Denied(401, "unauthenticated")
        return parent["principal_id"]


@transaction.atomic
def logout(token, clock):
    require_local()
    with connection.cursor() as cur:
        revoke(cur, token, clock())
