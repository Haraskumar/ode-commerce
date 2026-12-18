# ADR-0004: Verified identity and revocable access

**Status:** Proposed
**Date:** 2026-12-07

**Context:** Customers need one history across app/web; staff access can change while signed in. An order reference or a rider's old assignment must not grant access.

**Options and tradeoffs:** Opaque sessions require a database lookup but simplify revocation. Managed identity can reduce credential operations but adds cost, migration and integration work. Signed access tokens alone do not enforce current resource ownership.

**Decision:** Propose stable internal principals, OTP verification at checkout, revocable web/app sessions, privileged MFA and per-command resource checks. Select OTP service, verification/recovery limits and staff authentication path only after review.

**Consequences and risks:** Phone reallocation and recovery can expose history; define a reviewed recovery procedure. Minimize customer fields and avoid durable staff contact caches. Keep delivery codes separate from login credentials.

**Validation / rollback:** Test verified guest on second channel, disabled/expired session, scoped vendor download and reassignment with stale pending rider action. Migrate authentication by mapping identity providers to existing internal IDs, not by creating new order owners.

**Owner approval:** Pending. See the [pilot design](../ARCHITECTURE.md) and [decision register](../DECISIONS.md).

**Scoped update — D05d (18 December 2026).** For local workforce accounts only, replace the finite daily possession record with authenticator-app TOTP. [PyOTP](../SECURITY.md#workforce-factor-dependency) identifies the matched interval; atomically advance the counter under the account lock. A versioned envelope allows retained keys to read historical data. Preserve the earlier evidence below: its factor description is superseded. Lost credentials may be reported and held, not reset. No production identity or continuity policy follows from these local checks.

**Scoped exception — D05c (18 December 2026).** Local workforce only. Bind an individual password verifier to an internal principal, not to a client-supplied role or an existing customer. Require the second factor on every login and fresh credentials on owner commands. The dedicated loopback listener and console have different database capabilities. Opaque, digest-backed sessions let the existing PostgreSQL transaction serialize grant withdrawal and sensitive retries. Deny fixture selection on the listener. The local [factor and session design](../SECURITY.md#local-workforce-accounts) uses the existing dependencies; unlike an authenticator app, its offline possession record is finite. No production provider, recovery policy or replacement authority was approved.

**Scoped exception — D05b:** Haras subsequently chose same-origin web/API, a host-only HttpOnly cookie and Django CSRF for the local customer browser slice. The implementation uses HTTPS, Secure, SameSite=Lax and the existing digest-backed sessions. No new session store, live SMS contract, production domain or native transport is approved. The earlier evidence note describes the preceding in-process slice.

**Local evidence boundary (8 December 2026):** the disposable [customer login harness](../API_SPEC.md#disposable-customer-login-and-session-lifecycle) exercises server-side verification and revocation through an in-process test channel. It neither implements a production web/mobile transport nor approves this ADR. Haras still chooses the web/mobile session transport, internal or managed identity, the real OTP provider and the recovery policy before real-user access.
