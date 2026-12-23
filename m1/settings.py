"""Disposable M1 only. Ignore DATABASE_URL and all production settings."""
import os
import secrets

from . import limits

globals().update({k:v for k,v in vars(limits).items() if k.isupper()})

SECRET_KEY = secrets.token_hex(32)
DEBUG = False
ALLOWED_HOSTS = ["testserver", "localhost", "127.0.0.1"]
ROOT_URLCONF = "m1.urls"
INSTALLED_APPS = ["m1"]
USE_TZ = True
TIME_ZONE = "Asia/Kolkata"
MIDDLEWARE = []
ODE_DISPOSABLE = os.environ.get("ODE_M1_SYNTHETIC") == "disposable"
M1_ALLOW_SYNTHETIC_ACTOR = ODE_DISPOSABLE
M2_ALLOW_SYNTHETIC_STAFF = ODE_DISPOSABLE and os.environ.get("ODE_M2_STAFF") == "fixture"
CUSTOMER_AUTH_MODE = os.environ.get("ODE_M1_AUTH_MODE", "disabled")
LOCAL_LOGIN_KEY = os.environ.get("ODE_M1_AUTH_KEY") if ODE_DISPOSABLE else None
ODE_BROWSER_DEMO = ODE_DISPOSABLE and os.environ.get("ODE_BROWSER_MODE") == "loopback_tls"
ODE_DISPLAY_TEST_CODE = ODE_BROWSER_DEMO and os.environ.get("ODE_DISPLAY_TEST_CODE") == "fictional_only"
WORKFORCE_WEB = ODE_DISPOSABLE and os.environ.get("ODE_WORKFORCE_MODE") == "loopback_tls"
WORKFORCE_FACTOR_KEY = os.environ.get("ODE_WORKFORCE_FACTOR_KEY") if ODE_DISPOSABLE else None
WORKFORCE_ACTIVE = os.environ.get("ODE_WORKFORCE_ACTIVE") if ODE_DISPOSABLE else None
WORKFORCE_KEYS = os.environ.get("ODE_WORKFORCE_KEYS") if ODE_DISPOSABLE else None
if ODE_BROWSER_DEMO:
    from .web_config import WEB_SETTINGS
    globals().update(WEB_SETTINGS)
elif WORKFORCE_WEB:
    from .web_config import WORKFORCE_SETTINGS
    globals().update(WORKFORCE_SETTINGS)
DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": "ode_m1_test",
        "USER": os.environ["ODE_M1_ROLE"],
        "PASSWORD": os.environ["ODE_M1_PASSWORD"],
        "HOST": "127.0.0.1",
        "PORT": os.environ["ODE_M1_PORT"],
        "OPTIONS": {"connect_timeout": 3, "options": "-c lock_timeout=5000"},
    }
}
if ODE_DISPOSABLE and os.environ.get("ODE_WORKFORCE_ADMIN_PASSWORD") and not (WORKFORCE_WEB or ODE_BROWSER_DEMO):
    DATABASES["provision"] = {**DATABASES["default"], "USER":"ode_provision",
                              "PASSWORD":os.environ["ODE_WORKFORCE_ADMIN_PASSWORD"]}
