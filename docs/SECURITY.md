# Security baseline (draft; not an audit)
- Local, staging and production isolated; separate accounts/keys/db. Use fake data in development. No real credentials or customer records in AI chats, agent workspaces, test fixtures or Git.
- Use secret manager or injected environment secrets; only placeholders in .env.example. Ignore local secret files, but also scan staged and historical commits. If leaked, revoke/rotate immediately; deleting the file is insufficient.
- Backend deny-by-default RBAC, object ownership and warehouse/vendor/zone scoping. Apply field-level response filtering. Privileged MFA, session expiration/revocation, OTP rate limiting, anti-enumeration and account lifecycle controls.
- HTTPS, least privilege database accounts, encryption at rest, validation, dependency pinning and scans. Protect cookie sessions against CSRF as applicable; configure CORS and secure headers.
- Transactional stock reservation with expiry/release, server-side price calculation, verified gateway signatures, payment idempotency, reconciliation, controlled refund and audit trails. Never store raw payment credentials.
- Audit privileged changes without logging secrets, OTPs or unnecessary PII. Backups with restoration test; recovery objectives pending. Incident runbook and rollback before live launch.
- AI agent sandbox restricted to approved workspace; review command approvals, disable unnecessary network and outside-workspace access, no production credentials, no autonomous deployment. Do not run two agents editing the same branch concurrently.
- Privacy, retention, consumer protection, tax, food safety and vendor/seller obligations need qualified local review. No compliance guarantee is asserted.
