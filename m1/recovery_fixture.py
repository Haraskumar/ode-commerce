"""Populate only the disposable restore rehearsal, using actual authentication and owner commands."""
from datetime import timedelta
import secrets
from unittest.mock import patch

import django
django.setup()
from django.db import connection, transaction
from django.test import override_settings
from django.utils import timezone
import pyotp

from . import workforce, workforce_admin, workforce_factor
from .fixture import fixture_db


def enrol(login, invitation):
    password = secrets.token_urlsafe(32)
    with transaction.atomic(),connection.cursor() as cur:
        setup,token = workforce.authenticate(cur,"activate",{
            "login":login,"invitation":invitation,"password":password},"")
        auth = pyotp.parse_uri(setup["provisioningUri"])
        _,token = workforce.authenticate(cur,"confirm",{"code":auth.now()},token)
    return password,auth,token


def populate():
    initial = secrets.token_urlsafe(32)
    workforce_admin.bootstrap("restore-owner",initial)
    password,auth,_ = enrol("restore-owner",initial)
    instant = timezone.now()

    def manage(action,login,**fields):
        nonlocal instant
        instant += timedelta(seconds=30)
        with patch.object(workforce_factor,"verification_time",return_value=instant):
            return workforce_admin.manage("restore-owner",password,auth.at(instant),action,login,**fields)

    with fixture_db() as db:
        site = db.execute("SELECT id FROM site LIMIT 1").fetchone()[0]
    with override_settings(WORKFORCE_ACTIVE="next"):
        for login in ("active-rider","lost-rider","former-rider","invited","expired"):
            invitation = secrets.token_urlsafe(32)
            manage("create",login,invitation=invitation)
            if login.endswith("-rider"):
                manage("grant",login,role="rider",scope=site)
                enrol(login,invitation)
    manage("hold-factor","lost-rider")
    manage("revoke","former-rider",role="rider",scope=site)
    from . import intake
    instant += timedelta(seconds=30)
    # The eleventh owner action belongs to the next throttle window.
    with override_settings(ODE_OWNER_SITE=site), patch("m1.workforce.timezone.now",return_value=instant):
        intake.owner(("restore-owner",password,auth.at(instant)), ["pause","0","recovery_check"])
    with fixture_db() as db:
        db.execute("UPDATE workforce_account SET invite_until=now()-interval '1 hour' WHERE login='expired'")
        db.execute("""UPDATE principal SET enabled=false WHERE id=(
            SELECT principal_id FROM workforce_account WHERE login='former-rider')""")


if __name__=="__main__":
    populate()
