"""Workforce factor custody. Keys and ciphertext are not interchangeable with customer data."""
import hashlib
import json
import secrets
from uuid import UUID

from Cryptodome.Cipher import AES
from django.conf import settings
from django.views.decorators.debug import sensitive_variables

from .checkout import Denied

HEADER = b"ODE-WORKFORCE:1:"
CODE_COUNT = 32


@sensitive_variables()
def cipher(principal: UUID, nonce: bytes):
    key = bytes.fromhex(settings.WORKFORCE_FACTOR_KEY or "")
    if not settings.ODE_DISPOSABLE or len(key)!=32:
        raise ValueError("factor key unavailable")
    aes = AES.new(key,AES.MODE_GCM,nonce=nonce,mac_len=16)
    aes.update(HEADER+principal.bytes)
    return aes


@sensitive_variables()
def seal(principal: UUID, secret: str) -> bytes:
    try:
        nonce = secrets.token_bytes(12)
        data,tag = cipher(principal,nonce).encrypt_and_digest(secret.encode("ascii"))
        return HEADER+nonce+tag+data
    except (TypeError,ValueError):
        raise Denied(503,"factor_unavailable") from None


@sensitive_variables()
def open_secret(principal: UUID, factor: bytes) -> str:
    try:
        payload = bytes(factor)
        if not payload.startswith(HEADER):
            raise ValueError("unknown envelope")
        data = payload[len(HEADER):]
        return cipher(principal,data[:12]).decrypt_and_verify(data[28:],data[12:28]).decode("ascii")
    except (TypeError,ValueError):
        raise Denied(503,"factor_unavailable") from None


@sensitive_variables()
def enrol(principal: UUID):
    # A separate possession record, not recovery codes or a password-only fallback.
    # Only the authenticated, no-store setup response receives the random 192-bit values.
    codes = [secrets.token_urlsafe(24) for _ in range(CODE_COUNT)]
    hashes = [hashlib.sha256(code.encode("ascii")).hexdigest() for code in codes]
    return seal(principal,json.dumps(hashes)), {"lookupCodes":codes,"confirmationRequired":True}


@sensitive_variables()
def verify(principal: UUID, factor: bytes, code: str, last_step: int | None) -> int:
    if not isinstance(code,str) or len(code)!=32 or not code.isascii():
        raise Denied(401,"authentication_failed")
    hashes = json.loads(open_secret(principal,factor))
    candidate = hashlib.sha256(code.encode("ascii")).hexdigest()
    # A later code retires all earlier positions, including after a lost response.
    # Confirmation consumes the first. Replace the set before exhausting it.
    if last_step is None:
        if secrets.compare_digest(hashes[0],candidate):
            return 0
    else:
        for step in range(last_step+1,len(hashes)):
            if secrets.compare_digest(hashes[step],candidate):
                return step
    raise Denied(401,"authentication_failed")
