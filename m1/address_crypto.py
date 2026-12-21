"""Versioned AES-256-GCM envelope for one immutable logical address revision."""
import base64
import json
import os
import re
import secrets

from Cryptodome.Cipher import AES

from .checkout import Denied

MAGIC = b"ODE-ADDRESS:1:"
KID = re.compile(r"[A-Za-z0-9_-]{1,64}")


def context(row):
    return json.dumps([str(row["customer_id"]),str(row["address_id"]),row["version"],
                       str(row["site_id"]),row["locality"]], ensure_ascii=False,separators=(",",":")).encode()


def config(env):
    profile = env.get("ODE_ADDRESS_PROFILE")
    if profile not in ("synthetic","staging","production") or (
            (profile=="synthetic") != (env.get("ODE_M1_SYNTHETIC") in ("disposable", "rehearsal"))):
        raise ValueError("invalid key profile")
    prefix = "ODE_ADDRESS_"+profile.upper()
    return profile, env[prefix+"_ACTIVE"], json.loads(env[prefix+"_KEYS"])


def cipher_for(keys, kid, nonce, aad):
    if not KID.fullmatch(kid):
        raise ValueError("invalid key identifier")
    key = base64.b64decode(keys[kid],validate=True)
    if len(key)!=32:
        raise ValueError("invalid key size")
    cipher = AES.new(key,AES.MODE_GCM,nonce=nonce,mac_len=16)
    cipher.update(aad)
    return cipher


def seal(fields, row, env=None):
    try:
        profile,kid,keys = config(os.environ if env is None else env)
        header = MAGIC+kid.encode("ascii")+b":"
        nonce = secrets.token_bytes(12)
        cipher = cipher_for(keys,kid,nonce,header+profile.encode()+b":"+context(row))
        body,tag = cipher.encrypt_and_digest(json.dumps(fields,ensure_ascii=False).encode())
        return header+nonce+tag+body
    except (ValueError,KeyError,TypeError,AttributeError):
        raise Denied(503,"destination_protection_unavailable") from None


def open_fields(payload, row, env=None):
    try:
        profile,_,keys = config(os.environ if env is None else env)
        payload = bytes(payload)
        if not payload.startswith(MAGIC):
            raise ValueError("unsupported envelope")
        kid,body = payload[len(MAGIC):].split(b":",1)
        header = MAGIC+kid+b":"
        if len(body)<=28:
            raise ValueError("invalid envelope")
        cipher = cipher_for(keys,kid.decode("ascii"),body[:12],header+profile.encode()+b":"+context(row))
        return json.loads(cipher.decrypt_and_verify(body[28:],body[12:28]))
    except (ValueError,KeyError,TypeError,AttributeError):
        raise Denied(503,"destination_protection_unavailable") from None
