# ADR-0003: Mixed-seller collection, refunds and reconciliation

**Status:** Open
**Date:** 2026-12-07

**Context:** D01 confirms the sellers of goods, but D02 leaves the fee issuer, funding and settlement unresolved. An order OTP is not receipt of UPI or rider cash.

**Options and tradeoffs:** Evaluate provider-supported seller allocation at collection versus a contractually permitted collection followed by seller settlement. The first depends on seller onboarding/allocation support; the second adds liability, reconciliation and legal review. Neither is known to be available or lawful for this pilot.

**Decision:** No commercial route selected. Propose one customer-facing payable, seller-specific immutable goods bills, one identifiable fee and separate tender/refund/cash postings. Do not enable live mixed-seller collection or wallet redemption on partner bills on the strength of this ADR.

**Consequences and risks:** Keep provider, transaction, payer, seller, funding and receipt references distinct. Unknown funds stay under reconciliation; never invent a balancing issuer or silently convert a refund to credit.

**Validation / rollback:** With approved terms test AT-07/08/11/16 in sandbox and match provider statements, allocations and seller adjustments. If evidence fails, disable affected tender for rollout and resolve pending transactions on the original route; do not silently split checkout.

**Owner approval:** Pending. See the [pilot design](../ARCHITECTURE.md) and [decision register](../DECISIONS.md).
