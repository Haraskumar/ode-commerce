"""Local owner operations. Stable UUIDs, one configured site, one proof per mutation."""
from datetime import date, datetime, time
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


def label(value: str) -> str:
    if (not isinstance(value, str) or not value.strip() or len(value) > 128
            or any(unicodedata.category(c) in ("Cc", "Cs") for c in value)):
        raise ValueError("invalid display text")
    return value.strip()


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
    current = first(cur, """SELECT k.id,k.product_id,p.label,k.pack,k.requires_expiry
        FROM sku k JOIN product p ON p.id=k.product_id WHERE k.id=%s""", (identifier(sku),))
    if current:
        if (current["label"],current["pack"],current["requires_expiry"]) != (name,pack,requires_expiry):
            raise Denied(409, "sku_conflict")
        return current
    product = first(cur, "INSERT INTO product(label) VALUES (%s) RETURNING id", (name,))
    cur.execute("INSERT INTO sku(id,product_id,pack,requires_expiry) VALUES (%s,%s,%s,%s)",
                (sku,product["id"],pack,requires_expiry))
    return {"id":sku, "product_id":product["id"], "label":name, "pack":pack, "requires_expiry":requires_expiry}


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
        "offers": rows(cur, """SELECT o.id,o.seller_id,k.id AS sku_id,p.id AS product_id,p.label,k.pack,
                      o.unit_paise,o.mrp_paise,o.eligible,o.listed,v.units AS ceiling,f.units AS free,
                      a.units AS provisional FROM partner_site ps JOIN offer o USING(seller_id)
                      JOIN sku k ON k.id=o.sku_id JOIN product p ON p.id=k.product_id
                      JOIN partner_availability a ON a.offer_id=o.id
                      LEFT JOIN partner_verified_stock v ON v.offer_id=o.id
                      LEFT JOIN partner_free_stock f ON f.offer_id=o.id
                      WHERE ps.site_id=%s ORDER BY o.seller_id,k.id""", (selected(),)),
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
    "offer": (set_offer, (UUID, UUID, int, int, switch, switch)),
    "stock": (verify_stock, (UUID, int)),
    "show": (show, ()),
}


def parse(action: str, args: list[str]) -> tuple:
    if action not in COMMANDS or len(args) != len(COMMANDS[action][1]):
        raise ValueError("invalid command")
    return (action, *(convert(arg) for convert, arg in zip(COMMANDS[action][1], args)))


def run(owner: str, password: str, code: str, command: tuple) -> dict:
    action, *args = command
    if action not in COMMANDS or len(args) != len(COMMANDS[action][1]):
        raise ValueError("invalid command")
    with owner_action(owner, password, code) as (cur, actor):
        if action == "stock":
            return verify_stock(cur, actor, *args)  # Audit is inside the guarded DB operation.
        result = COMMANDS[action][0](cur, *args)
        if action != "show":
            details = {k: str(v) if isinstance(v, (UUID,datetime)) else v for k,v in result.items()}
            cur.execute("""INSERT INTO ode_setup.event(actor_id,site_id,action,reason,target_id,details)
                VALUES (%s,%s,%s,'local_setup',%s,%s)""",
                (actor,selected(),action,result["id"],Jsonb(details)))
        return result
