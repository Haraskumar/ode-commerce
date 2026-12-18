"""Private versioned destinations; DPAPI is a local historical read path only."""
import ctypes
from ctypes import wintypes
import json
import os
import unicodedata

from django.db import connection, transaction

from .checkout import Denied, first, rows
from . import address_crypto


class Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.c_void_p)]


def protect(data, *, decrypt=False):
    # OS-authenticated encryption using the service user's protected key, not the login/OTP key.
    if os.name != "nt":
        raise Denied(503, "destination_protection_unavailable")
    buffer = ctypes.create_string_buffer(data)
    src = Blob(len(data), ctypes.addressof(buffer))
    dst = Blob()
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    operation = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    operation.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                          ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    if not operation(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(dst)):
        raise Denied(503, "destination_protection_unavailable")
    try:
        return ctypes.string_at(dst.data,dst.size)
    finally:
        free = ctypes.WinDLL("kernel32").LocalFree
        free.argtypes = [ctypes.c_void_p]
        free.restype = ctypes.c_void_p
        free(dst.data)


def unpack(row, env=None):
    cipher = bytes(row["sealed"])
    # Explicit opt-in for historical Windows blobs only; never retry failed AEAD as legacy.
    environment = os.environ if env is None else env
    if (environment.get("ODE_M1_SYNTHETIC")=="disposable" and environment.get("ODE_ADDRESS_PROFILE")=="synthetic"
            and environment.get("ODE_ADDRESS_LEGACY_DPAPI")=="original-user"
            and cipher.startswith(bytes.fromhex("01000000d08c9ddf0115d1118c7a00c04fc297eb"))):
        return json.loads(protect(cipher,decrypt=True))
    return address_crypto.open_fields(cipher,row,environment)


def clean(value, limit, required=True):
    if (not isinstance(value,str) or len(value)>limit or (required and not value.strip())
            or any(unicodedata.category(ch) in ("Cc","Cs") for ch in value)):
        raise ValueError("invalid destination field")
    return value.strip()


def public(row):
    return {"addressId":row["id"],"version":row["version"],"siteId":row["site_id"],"locality":row["locality"],
            "saved":row["saved"],**unpack(row | {"address_id":row["id"]})}


@transaction.atomic
def book(actor, after):
    with connection.cursor() as cur:
        if not first(cur,"SELECT id FROM m1_checkout_customer(%s)",(actor,)):
            raise Denied(401,"unauthenticated")
        page = rows(cur,"SELECT * FROM m5_my_destinations(%s,NULL,%s)",(actor,after))
        return {"addresses":[public(row) for row in page[:50]],"next":page[49]["id"] if len(page)>50 else None}


@transaction.atomic
def remove(actor, target, expected):
    with connection.cursor() as cur:
        if not first(cur,"SELECT id FROM m1_checkout_customer(%s)",(actor,)):
            raise Denied(401,"unauthenticated")
        # All address mutations serialize on the same customer lock.
        if not first(cur,"SELECT version FROM m5_my_destinations(%s,%s,NULL)",(actor,target)):
            raise Denied(404,"not_found")
        if not first(cur,"SELECT m5_remove_destination(%s,%s,%s) AS removed",(actor,target,expected))["removed"]:
            raise Denied(409,"refresh_address")
        return {"removed":True}


@transaction.atomic
def write(actor, target, expected, site, area, saved, fields):
    with connection.cursor() as cur:
        # Serialize the owner, including absent rows and exact lost-response PUTs.
        owner = first(cur,"SELECT id FROM m1_checkout_customer(%s)",(actor,))
        if not owner:
            raise Denied(401,"unauthenticated")
        current = first(cur,"SELECT * FROM m5_my_destinations(%s,%s,NULL)",(actor,target))
        if current and current["version"]==expected+1 and str(current["site_id"])==site and (
                current["locality"]==area and current["saved"]==saved and
                unpack(current | {"address_id":target})==fields):
            return {"addressId":target,"version":current["version"]}
        if not current and expected:
            raise Denied(404,"not_found")
        cipher = address_crypto.seal(fields,{"customer_id":owner["id"],"address_id":target,"version":expected+1,
                                           "site_id":site,"locality":area})
        record = first(cur,"SELECT m5_write_destination(%s,%s,%s,%s,%s,%s,%s) AS version",
                       (actor,target,expected,site,area,saved,cipher))
        if record["version"]==-1:
            raise Denied(409,"unserved_locality")
        if record["version"] is None:
            if not current:
                raise Denied(404,"not_found")
            raise Denied(409,"address_conflict")
        return {"addressId":target,"version":record["version"]}
