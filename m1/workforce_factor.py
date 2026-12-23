"""TOTP for new enrolments; v1 look-up records are read only for explicit migration."""
import hashlib
import json
import re
import secrets
from uuid import UUID

from Cryptodome.Cipher import AES
from django.conf import settings
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables
import pyotp

from .checkout import Denied

LEGACY = b"ODE-WORKFORCE:1:"
HEADER = b"ODE-WORKFORCE:2:"
KID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def legacy(factor) -> bool:
    return bool(factor) and bytes(factor).startswith(LEGACY)


@sensitive_variables()
def cipher(principal: UUID, nonce: bytes, header: bytes, keys=None):
    # The fenced restore process supplies its own retained ring without loading web settings.
    if keys is None and not (settings.ODE_DISPOSABLE or getattr(settings, "ODE_LOCAL_OWNER", False)
                             or getattr(settings, "ODE_REHEARSAL", False) or getattr(settings, "ODE_PRIVATE", False)):
        raise ValueError("invalid environment")
    if header==LEGACY:
        key = bytes.fromhex(settings.WORKFORCE_FACTOR_KEY or "")
    else:
        kid = header[len(HEADER):-1].decode("ascii")
        if not KID.fullmatch(kid):
            raise ValueError("invalid key id")
        ring = json.loads(settings.WORKFORCE_KEYS) if keys is None else keys
        key = bytes.fromhex(ring[kid])
    if len(key)!=32:
        raise ValueError("factor key unavailable")
    aes = AES.new(key,AES.MODE_GCM,nonce=nonce,mac_len=16)
    aes.update(header+principal.bytes)
    if header!=LEGACY:
        aes.update(b"synthetic:totp:sha1:6:30")
    return aes


@sensitive_variables()
def seal(principal: UUID, secret: str, *, keys=None, active=None) -> bytes:
    try:
        kid = settings.WORKFORCE_ACTIVE if active is None else active
        if not KID.fullmatch(kid):
            raise ValueError("invalid key id")
        header = HEADER+kid.encode("ascii")+b":"
        nonce = secrets.token_bytes(12)
        data,tag = cipher(principal,nonce,header,keys).encrypt_and_digest(secret.encode("ascii"))
        return header+nonce+tag+data
    except (KeyError,TypeError,ValueError):
        raise Denied(503,"factor_unavailable") from None


@sensitive_variables()
def open_secret(principal: UUID, factor: bytes, *, keys=None) -> str:
    try:
        payload = bytes(factor)
        if legacy(payload):
            header,data = LEGACY,payload[len(LEGACY):]
        elif payload.startswith(HEADER):
            kid,data = payload[len(HEADER):].split(b":",1)
            header = HEADER+kid+b":"
        else:
            raise ValueError("unknown envelope")
        if len(data)<=28:
            raise ValueError("truncated envelope")
        return cipher(principal,data[:12],header,keys).decrypt_and_verify(data[28:],data[12:28]).decode("ascii")
    except (KeyError,TypeError,ValueError):
        raise Denied(503,"factor_unavailable") from None


@sensitive_variables()
def enrol(principal: UUID, login: str):
    secret = pyotp.random_base32()
    uri = pyotp.TOTP(secret).provisioning_uri(name=login,issuer_name="ODE Workforce")
    return seal(principal,secret), {"setupKey":secret,"provisioningUri":uri,"confirmationRequired":True}


def verification_time():
    return timezone.now()


@sensitive_variables()
def verify(principal: UUID, factor: bytes, code: str, last_step: int | None) -> int:
    if legacy(factor) or not isinstance(code,str) or not re.fullmatch("[0-9]{6}",code):
        raise Denied(401,"authentication_failed")
    totp = pyotp.TOTP(open_secret(principal,factor))
    try:
        matched = totp.verify_and_get_timecode(code,for_time=verification_time(),valid_window=1)
    except pyotp.OTPVerificationError:
        raise Denied(401,"authentication_failed") from None
    if last_step is not None and matched<=last_step:
        raise Denied(401,"authentication_failed")
    return matched


@sensitive_variables()
def prove_legacy(account, code: str):
    if (not legacy(account["factor"]) or not isinstance(code,str) or len(code)!=32 or not code.isascii()):
        raise Denied(401,"authentication_failed")
    hashes = json.loads(open_secret(account["principal_id"],account["factor"]))
    candidate = hashlib.sha256(code.encode("ascii")).hexdigest()
    if not any(secrets.compare_digest(candidate,h) for h in hashes[account["last_step"]+1:]):
        raise Denied(401,"authentication_failed")
