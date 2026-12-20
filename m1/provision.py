"""Local owner operations. Stable UUIDs, one configured site, one proof per mutation."""
from datetime import date, datetime, time
from hashlib import sha256
import json
import re
import unicodedata
from uuid import UUID, uuid5

from django.conf import settings
from psycopg.types.json import Jsonb

from .checkout import Denied, IST, POLICY, first, rows
from .workforce_admin import owner_action


def selected() -> UUID:
    site = getattr(settings, "ODE_OWNER_SITE", None)
    if not isinstance(site, UUID):
        raise Denied(403, "site_required")
    return site


SKU_CODE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{1,63}$")
RECEIPT_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{1,63}$")
INR_RE = re.compile(r"^(?:0|[1-9][0-9]{0,11})(?:\.[0-9]{1,2})?$")
SKU_NAMESPACE = UUID("6ba7b810-9dad-11d1-80b4-00c04fd430c8")


def label(value: str) -> str:
    if (not isinstance(value, str) or not value.strip() or len(value) > 128
            or any(unicodedata.category(c) in ("Cc", "Cs") for c in value)):
        raise ValueError("invalid display text")
    return value.strip()


def optional_text(value: str, maximum: int = 128) -> str:
    if not isinstance(value, str):
        raise ValueError("expected text")
    if any(unicodedata.category(c) in ("Cc", "Cs") for c in value):
        raise ValueError("invalid control character")
    cleaned = value.strip()
    if len(cleaned) > maximum:
        raise ValueError("text too long")
    return cleaned


def sku_code(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("expected sku code")
    # Validate original trimmed ASCII before uppercasing so non-ASCII ligatures (e.g. Aß, Aı) are rejected.
    cleaned = value.strip()
    if not cleaned.isascii() or not SKU_CODE_RE.fullmatch(cleaned):
        raise ValueError("invalid sku code")
    return cleaned.upper()


def receipt_ref(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("expected receipt reference")
    cleaned = value.strip()
    if not cleaned.isascii() or not RECEIPT_REF_RE.fullmatch(cleaned):
        raise ValueError("invalid receipt reference")
    return cleaned


def optional_ceiling(value: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, str):
        cleaned = value.strip().lower()
        if cleaned == "none":
            return None
        if not cleaned.isascii() or not cleaned.isdigit():
            raise ValueError("expected non-negative integer or 'none'")
        return number(int(cleaned))
    return number(value)


def alias_list(values) -> list[str]:
    if isinstance(values, str):
        items = values.split("|") if values.strip() else []
    elif isinstance(values, (list, tuple)):
        items = list(values)
    else:
        raise ValueError("expected alias list")
    result, seen = [], set()
    for raw in items:
        item = optional_text(raw, 64)
        if not item:
            continue
        key = item.casefold()
        if key not in seen:
            seen.add(key)
            result.append(item)
    if len(result) > 20:
        raise ValueError("too many aliases")
    return result


def names_map(name_gu: str = "", name_hi: str = "") -> dict:
    gu, hi = optional_text(name_gu), optional_text(name_hi)
    data = {}
    if gu:
        data["gu"] = gu
    if hi:
        data["hi"] = hi
    return data


def rupees_to_paise(raw: str, *, positive: bool = True) -> int:
    if not isinstance(raw, str):
        raise ValueError("expected decimal rupee string")
    text = raw.strip()
    if not INR_RE.fullmatch(text):
        raise ValueError("invalid rupee amount")
    whole, _, frac = text.partition(".")
    paise = int(whole) * 100 + int(frac.ljust(2, "0"))
    if paise > 2**63 - 1 or (positive and paise <= 0):
        raise ValueError("amount out of range")
    return paise


def number(value: int, minimum=0, maximum=2**31-1) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError("out of range")
    return value


def flag(value: bool) -> bool:
    if type(value) is not bool:
        raise ValueError("expected boolean")
    return value


def identifier(value: UUID) -> UUID:
    if not isinstance(value, UUID):
        raise ValueError("expected UUID")
    return value


def area(cur):
    return first(cur, """SELECT t.id,t.zone_id,t.seller_id,z.locality,z.active,s.label
        FROM site t JOIN zone z ON z.id=t.zone_id JOIN seller s ON s.id=t.seller_id
        WHERE t.id=%s AND s.own_stock""", (selected(),))


def require_area(cur):
    current = area(cur)
    if not current:
        raise Denied(409, "configure_area_first")
    return current


def shop(cur, seller: UUID):
    # An offer and its stock belong to the seller, not to a site. Never update a
    # shared seller through this single-site console, even if another link is inactive.
    return first(cur, """SELECT ps.seller_id AS id,s.label,ps.active,ps.prep_minutes,ps.response_minutes
        FROM partner_site ps JOIN seller s ON s.id=ps.seller_id
        WHERE ps.site_id=%s AND s.id=%s AND NOT s.own_stock
        AND NOT EXISTS (SELECT FROM partner_site x WHERE x.seller_id=s.id AND x.site_id<>ps.site_id)""",
        (selected(), identifier(seller)))


def check_grant(cur, target: UUID, action: str, role: str, scope: UUID) -> bool:
    current = require_area(cur)
    if role == "vendor":
        link = shop(cur, scope)
        if not link or (action == "grant" and not (link["active"] and current["active"])):
            raise Denied(409, "invalid_scope")
        existing = first(cur, """SELECT id FROM vendor_grant
            WHERE principal_id=%s AND seller_id=%s AND ended_at IS NULL""", (target,scope))
    elif role in ("manager", "rider") and scope == selected():
        existing = first(cur, """SELECT id FROM staff_grant
            WHERE principal_id=%s AND site_id=%s AND role=%s AND ended_at IS NULL""", (target,scope,role))
    else:
        raise Denied(409, "invalid_scope")
    return action == "grant" and existing is not None


def set_area(cur, locality: str, godown: str, active: bool) -> dict:
    locality, godown, active = label(locality), label(godown), flag(active)
    current = area(cur)
    if current:
        if current["locality"] != locality or first(cur, """SELECT FROM site
                WHERE id<>%s AND (zone_id=%s OR seller_id=%s)""",
                (selected(), current["zone_id"], current["seller_id"])) is not None:
            raise Denied(409, "area_conflict")
        cur.execute("UPDATE zone SET active=%s WHERE id=%s", (active,current["zone_id"]))
        cur.execute("UPDATE seller SET label=%s WHERE id=%s", (godown,current["seller_id"]))
    else:
        zone = first(cur, "INSERT INTO zone(locality,active) VALUES (%s,%s) RETURNING id", (locality,active))
        seller = first(cur, "INSERT INTO seller(label,own_stock) VALUES (%s,true) RETURNING id", (godown,))
        cur.execute("INSERT INTO site(id,zone_id,seller_id) VALUES (%s,%s,%s)", (selected(),zone["id"],seller["id"]))
    cur.execute("INSERT INTO policy(version) VALUES (%s) ON CONFLICT(version) DO NOTHING", (POLICY,))
    return require_area(cur)


def set_slot(cur, day: date, capacity: int) -> dict:
    if type(day) is not date:
        raise ValueError("expected service date")
    zone = require_area(cur)["zone_id"]
    start, end = (datetime.combine(day, time(hour), IST) for hour in (6,22))
    slot_id = uuid5(zone, day.isoformat())
    if first(cur, """SELECT id FROM slot WHERE zone_id=%s AND id<>%s AND starts_at<%s AND ends_at>%s""",
             (zone,slot_id,end,start)):
        raise Denied(409, "overlapping_slot")
    slot = first(cur, """INSERT INTO slot(id,zone_id,starts_at,ends_at,capacity) VALUES (%s,%s,%s,%s,%s)
        ON CONFLICT(id) DO UPDATE SET capacity=excluded.capacity WHERE slot.zone_id=excluded.zone_id
        AND slot.starts_at=excluded.starts_at AND slot.ends_at=excluded.ends_at AND slot.booked<=excluded.capacity
        RETURNING id,starts_at,ends_at,capacity,booked,closed""", (slot_id,zone,start,end,number(capacity)))
    if not slot:
        raise Denied(409, "slot_conflict")
    return slot


def set_shop(cur, seller: UUID, name: str, prep: int, response: int, active: bool) -> dict:
    require_area(cur)
    name, prep, response, active = label(name), number(prep,1,1440), number(response,1,1440), flag(active)
    if shop(cur, seller):
        cur.execute("UPDATE seller SET label=%s WHERE id=%s", (name,seller))
        cur.execute("""UPDATE partner_site SET prep_minutes=%s,response_minutes=%s,active=%s
            WHERE site_id=%s AND seller_id=%s""", (prep,response,active,selected(),seller))
    else:
        if first(cur, "SELECT id FROM seller WHERE id=%s", (seller,)):
            raise Denied(409, "seller_conflict")
        cur.execute("INSERT INTO seller(id,label,own_stock) VALUES (%s,%s,false)", (seller,name))
        cur.execute("""INSERT INTO partner_site(site_id,seller_id,active,prep_minutes,response_minutes)
                       VALUES (%s,%s,%s,%s,%s)""", (selected(),seller,active,prep,response))
    return shop(cur, seller)


def create_sku(cur, sku: UUID, name: str, pack: str, requires_expiry: bool) -> dict:
    require_area(cur)
    name, pack, requires_expiry = label(name), label(pack), flag(requires_expiry)
    current = first(cur, """SELECT k.id,k.product_id,k.code,p.label,k.pack,k.variant,k.requires_expiry
        FROM sku k JOIN product p ON p.id=k.product_id WHERE k.id=%s""", (identifier(sku),))
    if current:
        if (current["label"],current["pack"],current["requires_expiry"]) != (name,pack,requires_expiry):
            raise Denied(409, "sku_conflict")
        return current
    product = first(cur, "INSERT INTO product(label) VALUES (%s) RETURNING id", (name,))
    cur.execute("INSERT INTO sku(id,product_id,pack,requires_expiry) VALUES (%s,%s,%s,%s)",
                (sku,product["id"],pack,requires_expiry))
    return {"id":sku, "product_id":product["id"], "code":None, "label":name, "pack":pack,
            "variant":"", "requires_expiry":requires_expiry}


def sku_by_code(cur, code: str) -> dict | None:
    normalized = sku_code(code)
    row = first(cur, """SELECT k.id,k.product_id,k.code,k.pack,k.variant,k.requires_expiry,
        p.label,p.category,p.brand,p.aliases,p.names,
        (SELECT count(*) FROM sku s2 WHERE s2.product_id=k.product_id) AS product_sku_count
        FROM sku k JOIN product p ON p.id=k.product_id WHERE lower(k.code)=lower(%s)""", (normalized,))
    # Django's psycopg backend returns raw cursor jsonb values as strings.
    if row is not None and isinstance(row["names"], str):
        row["names"] = json.loads(row["names"])
    return row


def _meta_snapshot(row: dict) -> str:
    payload = [
        row["label"], row["names"], row["brand"], row["category"],
        list(row["aliases"]), row["pack"], row["variant"], row["requires_expiry"],
    ]
    return sha256(
        json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def master_impact(cur, sku_row: dict) -> dict:
    """List all sellers and sites sharing this SKU so master edits are reviewed before apply."""
    partner_rows = rows(cur, """SELECT DISTINCT o.seller_id, s.label AS seller_label, s.own_stock,
        ps.site_id, z.locality
        FROM offer o JOIN seller s ON s.id=o.seller_id
        LEFT JOIN partner_site ps ON ps.seller_id=s.id
        LEFT JOIN site t ON t.id=ps.site_id
        LEFT JOIN zone z ON z.id=t.zone_id
        WHERE o.sku_id=%s AND NOT s.own_stock
        ORDER BY ps.site_id NULLS FIRST, o.seller_id""", (sku_row["id"],))
    own_rows = rows(cur, """SELECT DISTINCT o.seller_id, s.label AS seller_label, s.own_stock,
        t.id AS site_id, z.locality
        FROM offer o JOIN seller s ON s.id=o.seller_id AND s.own_stock
        JOIN site t ON t.seller_id=s.id JOIN zone z ON z.id=t.zone_id
        WHERE o.sku_id=%s ORDER BY t.id, o.seller_id""", (sku_row["id"],))
    sites, sellers = {}, []
    for r in (*partner_rows, *own_rows):
        sid = str(r["site_id"]) if r["site_id"] else None
        if sid:
            sites[sid] = {"site_id": sid, "locality": r["locality"]}
        sellers.append({"seller_id": str(r["seller_id"]), "label": r["seller_label"],
                        "own_stock": r["own_stock"], "site_id": sid, "locality": r["locality"]})
    return {
        "sku_code": sku_row["code"], "sku_id": str(sku_row["id"]),
        "product_id": str(sku_row["product_id"]), "snapshot": _meta_snapshot(sku_row),
        "affected_sellers": sellers, "affected_sites": list(sites.values()),
    }


def master_approval_hash(*, operation: str, site_id: UUID | str, impact: dict,
                         proposed: dict, scope_seller_id: UUID | str | None = None) -> str:
    """Bind master-edit approval to op, scope, IDs, existing+proposed metadata and canonical seller/site membership."""
    sellers = sorted(
        (s["seller_id"], bool(s["own_stock"]), s["site_id"] or "")
        for s in impact["affected_sellers"]
    )
    sites = sorted(s["site_id"] for s in impact["affected_sites"])
    canonical = {
        "operation": operation,
        "site_id": str(site_id),
        "scope_seller_id": str(scope_seller_id) if scope_seller_id is not None else None,
        "product_id": impact["product_id"],
        "sku_id": impact["sku_id"],
        "sku_code": impact["sku_code"],
        "existing_snapshot": impact["snapshot"],
        "proposed": {
            "label": proposed["label"],
            "names": proposed["names"],
            "brand": proposed["brand"],
            "category": proposed["category"],
            "aliases": list(proposed["aliases"]),
        },
        "affected_sellers": sellers,
        "affected_sites": sites,
    }
    return sha256(
        json.dumps(canonical, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def preview_sku_meta(cur, code: str, name_en: str, name_gu: str, name_hi: str,
                     brand: str, category: str, aliases: str) -> dict:
    """Read-only preview binding proposed metadata, existing state, IDs and affected shops/sites."""
    require_area(cur)
    current = sku_by_code(cur, code)
    if not current:
        raise Denied(404, "sku_not_found")
    proposed = {
        "label": label(name_en), "names": names_map(name_gu, name_hi),
        "brand": optional_text(brand), "category": optional_text(category),
        "aliases": alias_list(aliases),
    }
    impact = master_impact(cur, current)
    approval = master_approval_hash(
        operation="sku_meta", site_id=selected(), impact=impact, proposed=proposed,
    )
    return {
        **impact,
        "operation": "sku_meta",
        "site_id": str(selected()),
        "approval_hash": approval,
        "product_sku_count": current["product_sku_count"],
        "current": {k: current[k] for k in ("label", "names", "brand", "category", "aliases", "pack", "variant", "requires_expiry")},
        "proposed": proposed,
    }


def upsert_sku_meta(cur, *, code: str, name_en: str, pack: str, requires_expiry: bool,
                    name_gu: str = "", name_hi: str = "", brand: str = "", category: str = "",
                    aliases=(), variant: str = "", update_master: bool = False,
                    expected_master_hash: str | None = None,
                    operation: str = "sku_meta",
                    scope_seller_id: UUID | None = None) -> tuple[str, dict, dict | None]:
    """Create or verify an immutable-code SKU; master metadata updates require explicit opt-in and reviewed approval hash."""
    require_area(cur)
    code = sku_code(code)
    name_en, pack, requires_expiry = label(name_en), label(pack), flag(requires_expiry)
    variant = optional_text(variant)
    brand, category = optional_text(brand), optional_text(category)
    aliases = alias_list(aliases)
    names = names_map(name_gu, name_hi)
    current = sku_by_code(cur, code)
    if not current:
        sku_id = uuid5(SKU_NAMESPACE, f"ode-sku:{code.lower()}")
        product = first(cur, """INSERT INTO product(label,category,brand,aliases,names)
            VALUES (%s,%s,%s,%s,%s) RETURNING id""", (name_en, category, brand, aliases, Jsonb(names)))
        cur.execute("""INSERT INTO sku(id,product_id,code,pack,variant,requires_expiry)
            VALUES (%s,%s,%s,%s,%s,%s)""", (sku_id, product["id"], code, pack, variant, requires_expiry))
        created = {"id": sku_id, "product_id": product["id"], "code": code, "label": name_en,
                   "names": names, "brand": brand, "category": category, "aliases": aliases,
                   "pack": pack, "variant": variant, "requires_expiry": requires_expiry}
        return "created", created, None
    if (current["pack"], current["variant"], current["requires_expiry"]) != (pack, variant, requires_expiry):
        raise Denied(409, "sku_conflict")
    cur_meta = (current["label"], current["names"], current["brand"], current["category"], list(current["aliases"]))
    new_meta = (name_en, names, brand, category, aliases)
    row = {k: current[k] for k in ("id","product_id","code","label","names","brand","category","aliases","pack","variant","requires_expiry")}
    if cur_meta == new_meta:
        return "unchanged", row, None
    if not flag(update_master):
        raise Denied(409, "master_conflict")
    if current["product_sku_count"] > 1:
        raise Denied(409, "shared_product_conflict")
    impact = master_impact(cur, current)
    proposed = {"label": name_en, "names": names, "brand": brand, "category": category, "aliases": aliases}
    required_hash = master_approval_hash(
        operation=operation, site_id=selected(), impact=impact,
        proposed=proposed, scope_seller_id=scope_seller_id,
    )
    supplied = expected_master_hash.strip().lower() if isinstance(expected_master_hash, str) else None
    if not supplied or supplied != required_hash:
        raise Denied(409, "stale_master", expected=supplied, current=required_hash,
                     operation=operation, site_id=str(selected()),
                     affected_sellers=impact["affected_sellers"],
                     affected_sites=impact["affected_sites"],
                     message="Run dry-run/sku-meta-preview for the exact proposed metadata and supply its approval hash.")
    cur.execute("""UPDATE product SET label=%s,category=%s,brand=%s,aliases=%s,names=%s
        WHERE id=%s""", (name_en, category, brand, aliases, Jsonb(names), current["product_id"]))
    updated = {**row, "label": name_en, "names": names, "brand": brand, "category": category, "aliases": aliases,
               "audit_scope": {"operation": operation,
                               "site_id": str(selected()),
                               "scope_seller_id": str(scope_seller_id) if scope_seller_id is not None else None,
                               "approval_hash": required_hash,
                               "previous_snapshot": impact["snapshot"],
                               "affected_sellers": impact["affected_sellers"],
                               "affected_sites": impact["affected_sites"]}}
    return "updated", updated, row


def update_sku_metadata(cur, code: str, name_en: str, name_gu: str, name_hi: str,
                        brand: str, category: str, aliases: str, expected_hash: str) -> dict:
    current = sku_by_code(cur, code)
    if not current:
        raise Denied(404, "sku_not_found")
    _, row, _ = upsert_sku_meta(
        cur, code=code, name_en=name_en, name_gu=name_gu, name_hi=name_hi,
        brand=brand, category=category, aliases=aliases,
        pack=current["pack"], variant=current["variant"],
        requires_expiry=current["requires_expiry"], update_master=True,
        expected_master_hash=expected_hash,
    )
    return row


def set_offer(cur, seller: UUID, sku: UUID, unit_paise: int, mrp_paise: int,
              eligible: bool, listed: bool) -> dict:
    require_area(cur)
    if not shop(cur, seller) or not first(cur, "SELECT id FROM sku WHERE id=%s", (identifier(sku),)):
        raise Denied(409, "invalid_scope_or_sku")
    price = number(unit_paise, 1, 2**63-1)
    mrp = number(mrp_paise, price, 2**63-1)
    return first(cur, """INSERT INTO offer(seller_id,sku_id,unit_paise,mrp_paise,eligible,listed)
        VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT(sku_id,seller_id) DO UPDATE SET
        unit_paise=excluded.unit_paise,mrp_paise=excluded.mrp_paise,
        eligible=excluded.eligible,listed=excluded.listed
        RETURNING id,seller_id,sku_id,unit_paise,mrp_paise,eligible,listed""",
        (seller,sku,price,mrp,flag(eligible),flag(listed)))


def upsert_offer(cur, seller: UUID, sku: UUID, unit_paise: int, mrp_paise: int,
                 eligible: bool, listed: bool) -> tuple[str, dict, dict | None]:
    """Seller-scoped offer upsert returning status and previous terms; never touches stock."""
    require_area(cur)
    if not shop(cur, seller) or not first(cur, "SELECT id FROM sku WHERE id=%s", (identifier(sku),)):
        raise Denied(409, "invalid_scope_or_sku")
    price = number(unit_paise, 1, 2**63-1)
    mrp = number(mrp_paise, price, 2**63-1)
    eligible, listed = flag(eligible), flag(listed)
    existing = first(cur, """SELECT id,seller_id,sku_id,unit_paise,mrp_paise,eligible,listed
        FROM offer WHERE sku_id=%s AND seller_id=%s""", (sku, seller))
    if existing and (existing["unit_paise"], existing["mrp_paise"], existing["eligible"], existing["listed"]) == (
        price, mrp, eligible, listed
    ):
        return "unchanged", existing, None
    row = set_offer(cur, seller, sku, price, mrp, eligible, listed)
    return ("updated" if existing else "created"), row, existing


def set_offer_by_code(cur, seller: UUID, code: str, price_inr: str, mrp_inr: str,
                      eligible: bool, listed: bool) -> dict:
    current = sku_by_code(cur, code)
    if not current:
        raise Denied(404, "sku_not_found")
    price = rupees_to_paise(price_inr, positive=True)
    mrp = rupees_to_paise(mrp_inr, positive=True)
    return set_offer(cur, seller, current["id"], price, mrp, eligible, listed)


def init_stock(cur, actor: UUID, offer: UUID, units: int) -> dict:
    """Create-only initial verified stock. Never overwrites or replenishes an existing row."""
    require_area(cur)
    result = first(cur, "SELECT * FROM ode_setup.init_stock(%s,%s,%s,%s)",
                   (actor, selected(), identifier(offer), number(units)))
    if not result:
        raise Denied(404, "offer_not_found")
    return {"id": offer, **result}


def _decode_json(value):
    return json.loads(value) if isinstance(value, str) else value


def adjust_stock(cur, actor: UUID, offer: UUID, delta: int, ref: str) -> dict:
    """Add (or subtract) physical packs idempotently using a caller-supplied receipt reference."""
    require_area(cur)
    value = number(delta, -(2**31 - 1), 2**31 - 1)
    if value == 0:
        raise ValueError("non-zero delta required")
    stable_ref = receipt_ref(ref)
    result = first(cur, "SELECT * FROM ode_setup.adjust_stock(%s,%s,%s,%s,%s)",
                   (actor, selected(), identifier(offer), value, stable_ref))
    if not result:
        raise Denied(404, "offer_not_found")
    status = result["status"]
    if status == "conflict":
        raise Denied(409, "receipt_conflict", ref=stable_ref)
    if status == "uninitialized":
        raise Denied(409, "stock_uninitialized", ref=stable_ref)
    if status == "below_committed":
        raise Denied(409, "below_committed_quantity", ref=stable_ref,
                     current={"ceiling": result["previous"], "committed": result["committed"]})
    if status == "overflow":
        raise Denied(409, "stock_overflow", ref=stable_ref)
    return {
        "id": offer, "status": status, "replayed": result["replayed"], "ref": result["ref"],
        "delta": value, "previous": result["previous"], "committed": result["committed"],
        "units": result["units"], "free": result["free"], "receipt": _decode_json(result["receipt"]),
    }


def set_free_stock(cur, actor: UUID, offer: UUID, free_units: int,
                   expected_ceiling: int | None, expected_committed: int,
                   ref: str | None = None) -> dict:
    """Reconcile unallocated packs only against the previously observed (ceiling, committed) snapshot."""
    require_area(cur)
    target_free = number(free_units)
    obs_ceiling = None if expected_ceiling is None else number(expected_ceiling)
    obs_committed = number(expected_committed, 0, 2**63 - 1)
    stable_ref = None if ref is None else receipt_ref(ref)
    result = first(cur, "SELECT * FROM ode_setup.set_free_stock(%s,%s,%s,%s,%s,%s,%s)",
                   (actor, selected(), identifier(offer), target_free, obs_ceiling, obs_committed, stable_ref))
    if not result:
        raise Denied(404, "offer_not_found")
    status = result["status"]
    if status == "conflict":
        raise Denied(409, "receipt_conflict", ref=stable_ref)
    if status == "stale":
        raise Denied(409, "stale_stock",
                     observed={"ceiling": obs_ceiling, "committed": obs_committed},
                     current={"ceiling": result["previous"], "committed": result["committed"], "free": result["free"]},
                     message="Stock changed since you last checked. Run show and recount unallocated packs only.")
    if status == "overflow":
        raise Denied(409, "stock_overflow")
    return {
        "id": offer, "status": status, "replayed": result["replayed"], "ref": result["ref"],
        "previous": result["previous"], "committed": result["committed"],
        "units": result["units"], "free": result["free"], "receipt": _decode_json(result["receipt"]),
    }


def create_sku_code(cur, code: str, name_en: str, pack: str, requires_expiry: bool, variant: str = "") -> dict:
    _, row, _ = upsert_sku_meta(cur, code=code, name_en=name_en, pack=pack,
                                requires_expiry=requires_expiry, variant=variant)
    return row


def verify_stock(cur, actor: UUID, offer: UUID, units: int) -> dict:
    require_area(cur)
    result = first(cur, "SELECT * FROM ode_setup.verify_stock(%s,%s,%s,%s)",
                   (actor, selected(), identifier(offer), number(units)))
    if not result:
        raise Denied(404, "offer_not_found")
    if result["units"] is None:
        raise Denied(409, "below_committed_quantity")
    return {"id":offer, **result}


def show(cur) -> dict:
    current = require_area(cur)
    offers = rows(cur, """SELECT o.id,o.seller_id,k.id AS sku_id,k.code AS sku_code,p.id AS product_id,
                      p.label,p.names,p.brand,p.category,p.aliases,k.pack,k.variant,
                      o.unit_paise,o.mrp_paise,o.eligible,o.listed,v.units AS ceiling,
                      coalesce(ss.accepted_open,0) AS accepted_open,
                      coalesce(ss.delivered,0) AS delivered,
                      coalesce(ss.committed,0) AS committed,
                      f.units AS free,a.units AS provisional
                      FROM partner_site ps JOIN offer o USING(seller_id)
                      JOIN sku k ON k.id=o.sku_id JOIN product p ON p.id=k.product_id
                      JOIN partner_availability a ON a.offer_id=o.id
                      LEFT JOIN partner_verified_stock v ON v.offer_id=o.id
                      LEFT JOIN partner_free_stock f ON f.offer_id=o.id
                      LEFT JOIN ode_setup.stock_summary(%s) ss ON ss.offer_id=o.id
                      WHERE ps.site_id=%s ORDER BY o.seller_id,k.id""", (selected(),selected()))
    for item in offers:
        item["observed"] = {"ceiling": item["ceiling"], "committed": item["committed"]}
    return {
        "area": current,
        "slots": rows(cur, """SELECT id,starts_at,ends_at,capacity,booked,closed FROM slot
                      WHERE zone_id=%s ORDER BY starts_at""", (current["zone_id"],)),
        "shops": rows(cur, """SELECT s.id,s.label,ps.active,ps.prep_minutes,ps.response_minutes
                      FROM partner_site ps JOIN seller s ON s.id=ps.seller_id AND NOT s.own_stock
                      WHERE ps.site_id=%s ORDER BY s.id""", (selected(),)),
        "grants": rows(cur, """SELECT id,principal_id,role,site_id AS scope FROM staff_grant
                      WHERE site_id=%s AND ended_at IS NULL UNION ALL
                      SELECT g.id,g.principal_id,'vendor',g.seller_id FROM vendor_grant g
                      JOIN partner_site ps ON ps.seller_id=g.seller_id
                      WHERE ps.site_id=%s AND g.ended_at IS NULL ORDER BY id""", (selected(),selected())),
        "offers": offers,
    }


def switch(value: str) -> bool:
    if value not in ("on", "off"):
        raise ValueError("expected on or off")
    return value == "on"


# Only the console converts text. Subsequent importers use typed values directly.
COMMANDS = {
    "area": (set_area, (str, str, switch)),
    "slot": (set_slot, (date.fromisoformat, int)),
    "shop": (set_shop, (UUID, str, int, int, switch)),
    "sku": (create_sku, (UUID, str, str, switch)),
    "sku-code": (create_sku_code, (str, str, str, switch, str)),
    "sku-meta-preview": (preview_sku_meta, (str, str, str, str, str, str, str)),
    "sku-meta": (update_sku_metadata, (str, str, str, str, str, str, str, str)),
    "offer": (set_offer, (UUID, UUID, int, int, switch, switch)),
    "offer-code": (set_offer_by_code, (UUID, str, str, str, switch, switch)),
    "stock": (verify_stock, (UUID, int)),
    "stock-add": (adjust_stock, (UUID, int, str)),
    "stock-free": (set_free_stock, (UUID, int, optional_ceiling, int, str)),
    "show": (show, ()),
}


def parse(action: str, args: list[str]) -> tuple:
    if action not in COMMANDS:
        raise ValueError("invalid command")
    converters = COMMANDS[action][1]
    if action == "stock-free" and len(args) == 4:
        return (action, *(convert(arg) for convert, arg in zip(converters[:4], args)))
    if len(args) != len(converters):
        raise ValueError("invalid command")
    return (action, *(convert(arg) for convert, arg in zip(converters, args)))


def run(owner: str, password: str, code: str, command: tuple) -> dict:
    action, *args = command
    if action not in COMMANDS:
        raise ValueError("invalid command")
    expected_len = len(COMMANDS[action][1])
    if action == "stock-free" and len(args) not in (4, 5):
        raise ValueError("invalid command")
    if action != "stock-free" and len(args) != expected_len:
        raise ValueError("invalid command")
    with owner_action(owner, password, code) as (cur, actor):
        if action in ("stock", "stock-add", "stock-free"):
            return COMMANDS[action][0](cur, actor, *args)  # Audit is inside the guarded DB operation.
        result = COMMANDS[action][0](cur, *args)
        if action not in ("show", "sku-meta-preview"):
            event_action = "sku" if action in ("sku-code", "sku-meta") else "offer" if action == "offer-code" else action
            details = {k: str(v) if isinstance(v, (UUID,datetime)) else v for k,v in result.items()}
            cur.execute("""INSERT INTO ode_setup.event(actor_id,site_id,action,reason,target_id,details)
                VALUES (%s,%s,%s,'local_setup',%s,%s)""",
                (actor,selected(),event_action,result["id"],Jsonb(details)))
        return result
