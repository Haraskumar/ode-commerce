"""Only admission of a new purchase participates in the site pause."""
import re
from django.db import connection

from .checkout import Denied, first, rows


def lock(cur, site, *, write):
    # Shared submit vs exclusive owner, held to commit. Read in a NEW statement
    # after waiting so READ COMMITTED sees the winning change, even on first use.
    operation = "pg_advisory_xact_lock" if write else "pg_advisory_xact_lock_shared"
    cur.execute(f"SELECT {operation}(hashtextextended(%s,0))", ("intake:"+str(site),))


def state(cur, site):
    result = first(cur, "SELECT paused,version FROM intake_state WHERE site_id=%s", (site,))
    if not result:
        raise Denied(404,"site_not_found")
    return result


def require_open(cur, site):
    lock(cur, site, write=False)
    if state(cur, site)["paused"]:
        raise Denied(409,"intake_paused")


def record(cur, actor, site, paused, expected, reason):
    lock(cur, site, write=True)
    current = state(cur, site)
    if current["version"] != expected:
        # Version is the intent key. Never execute an old pause after a later resume.
        prior = first(cur, """SELECT actor_id,paused,reason FROM ode_setup.intake_event
                             WHERE site_id=%s AND version=%s""", (site,expected+1))
        if prior == {"actor_id":actor, "paused":paused, "reason":reason}:
            return dict(current, replay=True)
        raise Denied(409,"stale_intake")
    if current["paused"]==paused:
        raise Denied(409,"already_set")
    cur.execute("""INSERT INTO ode_setup.intake_event(site_id,version,actor_id,paused,reason)
                   VALUES (%s,%s,%s,%s,%s)""", (site,expected+1,actor,paused,reason))
    return state(cur, site)


def owner(credentials, args):
    from .provision import selected
    from .workforce_admin import owner_action
    with owner_action(*credentials) as (cur,actor):
        site = selected()
        if args==["status"]:
            return state(cur,site)
        if (len(args)!=3 or args[0] not in ("pause","resume") or not re.fullmatch("[0-9]{1,18}",args[1])
                or not re.fullmatch("[a-z][a-z_]{2,47}",args[2])):
            raise ValueError("expected pause/resume, observed version and a short reason code")
        return record(cur,actor,site,args[0]=="pause",int(args[1]),args[2])


def manager(actor):
    from .packing import visibility
    with connection.cursor() as cur:
        scope, params = visibility(cur,actor,"manager")
        return rows(cur, """SELECT q.site_id AS "siteId",q.paused,q.version FROM
            (SELECT i.*,s.zone_id FROM intake_state i JOIN site s ON s.id=i.site_id) q
            WHERE true""" + scope + " ORDER BY q.site_id", params)
