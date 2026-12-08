# ADR-0001: Pilot service and transaction boundaries

**Status:** Proposed
**Date:** 2026-12-07

**Context:** One mixed order spans seller goods, one fee, stock and fulfilment. One operator must diagnose and restore it.

**Options and tradeoffs:** One modular process and SQL transaction reduce coordination. Direct-to-database clients make resource policy harder to review. Separate services add distributed recovery and release coordination.

**Decision:** Use one versioned backend plus same-release durable job runner, SQL store and private bill objects. Commit domain effects and pending jobs together; reconcile external effects separately.

**Consequences and risks:** Shared deployment and database concentrate failure risk. Keep module-owned writes and scoped queries; avoid unreviewed cross-module table updates.

**Validation / rollback:** Run the G4 COD slice, synchronized last-unit and packing races, worker crash/retry and isolated restore. Scale workers first; extract a service only with measured evidence and a new ADR.

**Owner approval:** Pending. See the [pilot design](../ARCHITECTURE.md) and [decision register](../DECISIONS.md).
