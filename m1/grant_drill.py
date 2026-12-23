"""Disposable pre-grant fixture: compare fresh roles with every mode transition."""
from psycopg import errors, sql

from .db_grants import runtime_grants

MODES = ((False, False), (True, False), (True, True))
TABLES = ("assignment_seen", "shop_shortage", "followup_review", "workforce_account",
          "workforce_budget", "workforce_session", "workforce_security_event",
          "workforce_admin_event", "workforce_recovery")


def rights(db):
    # Includes implicit PUBLIC, effective memberships, column grants and non-table objects.
    return db.execute("""
        SELECT rolname,relname,has_table_privilege(r.oid,c.oid,'SELECT'),
               has_table_privilege(r.oid,c.oid,'INSERT'),has_table_privilege(r.oid,c.oid,'UPDATE'),
               has_table_privilege(r.oid,c.oid,'DELETE,TRUNCATE'),
               ARRAY(SELECT attname FROM pg_attribute a WHERE attrelid=c.oid AND attnum>0
                     AND has_column_privilege(r.oid,c.oid,attnum,'UPDATE') ORDER BY attnum)
        FROM pg_roles r CROSS JOIN pg_class c WHERE rolname IN ('ode_checkout','ode_operator','ode_provision')
        AND relnamespace='public'::regnamespace AND relname=ANY(%s) ORDER BY 1,2
    """, (list(TABLES),)).fetchall()


def exercise(db, mode, inherits):
    if db.execute("""SELECT has_function_privilege('public','workforce_enabled(uuid)','EXECUTE')
            OR has_function_privilege('public','workforce_revoke(uuid)','EXECUTE')
            OR has_schema_privilege('public','public','CREATE')
            OR EXISTS (SELECT FROM pg_class WHERE relnamespace='public'::regnamespace
                AND relname=ANY(%s) AND has_table_privilege('public',oid,'SELECT,INSERT,UPDATE,DELETE'))""",
                  (list(TABLES),)).fetchone()[0]:
        raise AssertionError("unexpected PUBLIC rights")
    if db.execute("""SELECT has_function_privilege('ode_provision','workforce_enabled(uuid)','EXECUTE'),
        has_table_privilege('ode_provision','workforce_account','INSERT'),
        has_table_privilege('ode_provision','workforce_admin_event','INSERT'),
        has_table_privilege('ode_provision','workforce_session','INSERT')""").fetchone() != (mode[0],)*3+(False,):
        raise AssertionError("provisioning privilege drift")
    for role in ("ode_checkout", "ode_operator"):
        allowed = mode[0] and ((role == "ode_operator") if mode[1] else (role == "ode_checkout" or inherits))
        with db.transaction(force_rollback=True):
            db.execute(sql.SQL("SET LOCAL ROLE {}").format(sql.Identifier(role)))
            def probe(statement, expected):
                try:
                    with db.transaction():
                        db.execute(statement)
                except errors.InsufficientPrivilege:
                    if expected:
                        raise
                else:
                    if not expected:
                        raise AssertionError((role, mode, statement))

            for name in TABLES:
                read = allowed and name in TABLES[:6]
                write = allowed and name in TABLES[:7] and name != "workforce_account"
                probe(f"SELECT * FROM {name} LIMIT 0", read)
                # This does not depend on SELECT permission on the target.
                probe(f"INSERT INTO {name} SELECT (NULL::{name}).* WHERE false", write)
                broad, edit = db.execute("SELECT has_table_privilege(%s,'UPDATE,DELETE,TRUNCATE'),"
                                         "has_any_column_privilege(%s,'UPDATE')", (name,name)).fetchone()
                if broad or edit != (allowed and name in TABLES[3:6]):
                    raise AssertionError("excess write privilege on "+name)
            probe("UPDATE workforce_session SET revoked_at=NULL WHERE false", allowed)
            probe("UPDATE workforce_account SET last_step=NULL WHERE false", allowed)
            probe("UPDATE workforce_budget SET attempts=1 WHERE false", allowed)
            probe("SELECT workforce_enabled(NULL)", allowed)
            probe("SELECT workforce_revoke(NULL)", False)
            if db.execute("""SELECT NOT has_schema_privilege('public','USAGE')
                    OR has_schema_privilege('public','CREATE') OR has_schema_privilege('ode_setup','USAGE')
                    OR EXISTS (SELECT FROM pg_class WHERE relkind='S' AND relnamespace='public'::regnamespace
                               AND CASE WHEN relkind='S' THEN has_sequence_privilege(oid,'SELECT,UPDATE,USAGE')
                                        ELSE false END)""").fetchone()[0]:
                raise AssertionError("schema or sequence drift")


def run(db):
    db.execute("CREATE ROLE ode_provision")
    differences = 0
    for membership in ("inherit", "independent", "noinherit"):
        with db.transaction(force_rollback=True):
            inherits = membership == "inherit"
            db.execute("CREATE ROLE ode_operator")
            if inherits:
                db.execute("GRANT ode_checkout TO ode_operator WITH INHERIT TRUE")
            elif membership == "noinherit":
                db.execute("GRANT ode_checkout TO ode_operator WITH INHERIT FALSE, SET FALSE")
            fresh = {}
            for mode in MODES:
                with db.transaction(force_rollback=True):
                    runtime_grants(db, workforce=mode[0], combined=mode[1])
                    fresh[mode] = rights(db)
                    exercise(db, mode, inherits)
            for before in MODES:
                for after in MODES:
                    with db.transaction(force_rollback=True):
                        for workforce, combined in (before, after, after):
                            runtime_grants(db, workforce=workforce, combined=combined)
                        drift = [row for row in rights(db) if row not in fresh[after]]
                        if drift:
                            for row in drift:
                                print("OBS-01", inherits, before, after, row[:6], len(row[6]))
                            differences += 1
                            continue
                        exercise(db, after, inherits)
    if differences:
        raise AssertionError(f"{differences} transitions differ from fresh grants")
    print("PASS fresh + 27 repeated role transitions, effective SQL, PUBLIC, schema, sequence and function checks")
