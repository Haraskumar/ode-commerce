"""One-shot initializer for a newly created rehearsal DB. Not imported by HTTP."""
import json
from pathlib import Path
import sys
from uuid import UUID

import django
from django.conf import settings
from django.core.management import call_command
from django.db import connection, transaction

from .db_grants import rehearsal_grants
from .local_owner import database
from .rehearsal import DB, HOME


def initialize(port, password, instance, site):
    config = database(port, "ode_init", password) | {"NAME":DB}
    settings.configure(INSTALLED_APPS=["m1"], USE_TZ=True, DATABASES={"default":config})
    django.setup()
    with connection.cursor() as cur:
        cur.execute("SHOW data_directory")
        if Path(cur.fetchone()[0]).resolve() != HOME/str(UUID(instance))/"data":
            raise ValueError("unexpected database")
        cur.execute("SELECT to_regclass('public.django_migrations')")
        if cur.fetchone()[0]:
            raise ValueError("not empty")
    call_command("migrate", interactive=False, verbosity=0)
    with transaction.atomic(), connection.cursor() as cur:
        rehearsal_grants(cur)
        cur.execute("""CREATE SCHEMA ode_shift;
            CREATE TABLE ode_shift.marker(instance uuid PRIMARY KEY, site_id uuid NOT NULL);
            GRANT USAGE ON SCHEMA ode_shift TO ode_operator,ode_checkout,ode_provision;
            GRANT SELECT ON ode_shift.marker,django_migrations TO ode_operator,ode_checkout,ode_provision""")
        cur.execute("INSERT INTO ode_shift.marker VALUES (%s,%s)", (UUID(instance), UUID(site)))


if __name__ == "__main__":
    initialize(*json.load(sys.stdin))
