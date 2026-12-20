"""One local demonstration origin. Nothing here opts production into fake OTP."""
import os

PORT = int(os.environ.get("ODE_DEMO_PORT", "8765"))
CUSTOMER_PORT = int(os.environ.get("ODE_DEMO_CUSTOMER_PORT", "8766"))
AUTHORITY = f"127.0.0.1:{PORT}"
ORIGIN = f"https://{AUTHORITY}"
CUSTOMER_AUTHORITY = f"localhost:{CUSTOMER_PORT}"
COOKIE = "__Host-ode_customer"
DEMO_PHONE = "+12025550100"

WEB_SETTINGS = {
    "ROOT_URLCONF": "m1.web",
    "ALLOWED_HOSTS": ["127.0.0.1"],
    "M1_ALLOW_SYNTHETIC_ACTOR": False,
    "MIDDLEWARE": [
        "m1.web.LoopbackBoundary",
        "django.middleware.csrf.CsrfViewMiddleware",
        "m1.web.CustomerCookie",
    ],
    "CSRF_FAILURE_VIEW": "m1.web.csrf_failure",
    "CSRF_COOKIE_NAME": "__Host-ode_csrf",
    "CSRF_COOKIE_DOMAIN": None,
    "CSRF_COOKIE_PATH": "/",
    "CSRF_COOKIE_SECURE": True,
    "CSRF_COOKIE_HTTPONLY": True,
    "CSRF_COOKIE_AGE": None,
    "CSRF_COOKIE_SAMESITE": "Lax",
    "CSRF_TRUSTED_ORIGINS": [],
    # Keep a rejection signal without interpolating URL, Referer or request details.
    "LOGGING": {
        "version": 1,
        "disable_existing_loggers": False,
        "formatters": {"event": {"format": "%(levelname)s %(name)s"}},
        "handlers": {"event": {"class": "logging.StreamHandler", "formatter": "event"}},
        "loggers": {name: {"handlers": ["event"], "level": "WARNING", "propagate": False}
                    for name in ("django.request", "django.security")},
    },
}

WORKFORCE_COOKIE = "__Host-ode_workforce"
WORKFORCE_SETTINGS = {
    **WEB_SETTINGS,
    "WORKFORCE_WEB": True,
    "M2_ALLOW_SYNTHETIC_STAFF": False,
    "ROOT_URLCONF": "m1.workforce_web",
    "CSRF_COOKIE_NAME": "__Host-ode_workforce_csrf",
    "CSRF_COOKIE_SAMESITE": "Strict",
    "MIDDLEWARE": [
        "m1.workforce_web.WorkforceBoundary",
        "django.middleware.csrf.CsrfViewMiddleware",
        "m1.workforce_web.WorkforceCookie",
    ],
}
