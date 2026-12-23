"""Shared synthetic thresholds; not approved operating policy."""
# Deterministic test thresholds, not operating policy or provider settings.
LOGIN_CODE_SECONDS = 120
LOGIN_SESSION_SECONDS = 1800
LOGIN_WINDOW_SECONDS = 300
LOGIN_MAX_ATTEMPTS = 3
LOGIN_PHONE_SENDS = 4
LOGIN_SOURCE_SENDS = 40
LOGIN_GLOBAL_SENDS = 200
# Disposable delivery fixture only, independent of login challenge limits.
DELIVERY_CODE_SECONDS = 300
DELIVERY_BUDGET_SECONDS = 900
DELIVERY_MAX_ATTEMPTS = 3
DELIVERY_MAX_ISSUES = 3
# Local rehearsal only; use separate budgets from customer SMS and delivery proof.
WORKFORCE_WINDOW = 300
WORKFORCE_ACCOUNT_LIMIT = 10
WORKFORCE_PEER_LIMIT = 80
WORKFORCE_GLOBAL_LIMIT = 300
WORKFORCE_IDLE = 900
WORKFORCE_ABSOLUTE = 28800
WORKFORCE_ENROL = 600
WORKFORCE_INVITE = 1800
DATA_UPLOAD_MAX_MEMORY_SIZE = 4096
# Fixture policy, not a production abuse threshold.
M1_COD_CAP = 2
