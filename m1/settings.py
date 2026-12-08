"""Disposable M1 only. Ignore DATABASE_URL and all production settings."""
import os
import secrets

SECRET_KEY = secrets.token_hex(32)
DEBUG = False
ALLOWED_HOSTS = ["testserver", "localhost", "127.0.0.1"]
ROOT_URLCONF = "m1.urls"
INSTALLED_APPS = ["m1"]
USE_TZ = True
TIME_ZONE = "Asia/Kolkata"
MIDDLEWARE = []
M1_ALLOW_SYNTHETIC_ACTOR = os.environ.get("ODE_M1_SYNTHETIC") == "disposable"
DATA_UPLOAD_MAX_MEMORY_SIZE = 4096
# Fixture policy, not a production abuse threshold.
M1_COD_CAP = 2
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
