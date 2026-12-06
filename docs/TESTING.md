# Test and release requirements
## Minimum coverage by risk
Unit: price/discount/fee calculations, state transitions, reservation rules, eligibility and authorization helpers.
Integration: DB transactions and concurrency, migrations, API authorization, vendor scoping, gateway signature and duplicate/reordered webhook handling, partial refunds, reconciliation.
E2E: customer COD and online sandbox orders, mixed vendor order, missing stock, packing, rider assignment, delivery proof, failed delivery, return and support. Test on low-end Android and unreliable network.
Security negatives: IDOR across customers, riders and vendors; privileged field leakage; tampered amount; expired/revoked sessions; OTP abuse; replay; input injection; secret/dependency scan.
Operations: load test with documented workload, backup restore, rollback, monitoring alerts and payment discrepancy handling.

## Definition of done
Approved issue and acceptance criteria; reviewed diff; appropriate tests actually run and recorded; lint/typecheck/build pass where applicable; no unresolved critical security defects; docs and migration/rollback notes updated; human merge. No production release solely because an AI reports success. Gateway live activation requires explicit approval and verified sandbox tests. Tests not yet run because no application exists.
