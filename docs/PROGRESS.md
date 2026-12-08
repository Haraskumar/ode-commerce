# Project progress
2026-12-06 — G0 planning documentation starter created from the prior PRD conversation. No code, live repository, account configuration or tests completed. Owner review pending.

2026-12-08 — Haras approved D05a for the local synthetic M1 slice. Added the Django checkout command, initial PostgreSQL migration and isolated Windows runner. MV-01–08 passed on a fresh loopback-only PostgreSQL 17.12 cluster; no staging, production, real identities or money. [Results](TESTING.md#m1-verification-matrix). Next: independent review of the transaction, migration and fixture boundary before extending to packing. No merge or release authorization.

2026-12-08 — Independent M1 review follow-up: tightened lock privileges, sealed initial bill facts, added scope checks and covered failure/retry paths. Nine focused checks and the full nineteen-test suite passed on separate disposable PostgreSQL clusters. [Evidence](TESTING.md#m1-verification-matrix). No new milestone or release approved.

2026-12-08 — Local catalogue, owned cart and server quote now feed existing M1 checkout. [Shopping evidence](TESTING.md#local-catalogue-cart-and-quote-evidence): 7 focused and 26 total tests passed on separate disposable clusters. Independent review pending; no production scope or release change.

2026-12-08 — Local customer phone challenge and revocable session now feed the synthetic shopping/checkout flow. Focused 7/7 and full 43/43 passed; demo retained exactly one purchase/hold/booking on retry and denied order access after logout. Web/native transport, production identity/recovery and OTP provider selection remain open under ADR-0004/D05. No real-customer activation.

2026-12-08 — Local identity review corrections: parent-first session lock, irreversible revocation timestamp, missing-peer rejection and committed disabled-code cleanup. [Focused and full regression evidence](TESTING.md#customer-identity-local-runs). No change to provider, credential transport, recovery policy or release status.

## Session entry template
Date / issue ID / branch / agent and model / goal / files changed / commands and test outcomes / review findings / decisions / blockers / next task / human approval.
