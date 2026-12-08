# Engineering standards

Start with the [shared workflow](../AGENTS.md), the feature's [PRD requirements and acceptance cases](PRD.md#9-acceptance-cases-and-release-evidence) and the [decision register](DECISIONS.md). An owner request or approved issue establishes scope. Design the affected slice, not every future feature. The [architecture](ARCHITECTURE.md), [schema](DATABASE_SCHEMA.md) and [API](API_SPEC.md) are design inputs, not approved contracts.

## Make a change easy to reason about

- Name values by meaning and unit: `eligibleSubtotalPaise`, not `total`; `packingCompletedAt`, not `done`. Give public inputs, outputs, errors and states explicit types where supported. Define whether a timestamp is an instant or a local delivery window (India time).
- Give each function one checkable result. A quote calculates amounts; it does not reserve stock or send a notification. A checkout operation coordinates them and records the quote it accepted. Validate quantities, allowed states and identifiers at the boundary; derive actor, seller scope, prices and privileges on the server.
- Separate catalogue/stock, quotes/orders, fulfilment, billing/payments and access responsibilities. Keep domain calculations independent of UI and provider payloads. These are code boundaries, not a requirement for separate services. Reuse a tested rule when callers need the same answer; do not build a generic workflow engine just because packing and payment both have statuses.
- Give failures actionable meanings: a stale quote needs review, insufficient stock needs a revised cart, an unknown payment result needs reconciliation, not a second charge. Return safe errors and a correlation reference. Log the operation, outcome and necessary internal references, not request bodies, addresses, phone numbers, codes or credentials.

## Preserve the facts of an order

| Change | Engineering rule | Review example |
|---|---|---|
| Quote or adjustment | One backend fee calculation for both customer channels and packing adjustments. Use integer paise, document rounding and allocation, and conserve the total. Snapshot seller, unit prices, discounts, eligibility, fee rules and quoted amounts. Never recalculate a historical invoice from today's catalogue. | AT-16: one checkout, three goods issuers and one fee; goods plus fee reconcile before applying tender. D02 stays open: a total does not designate the fee issuer. |
| Shortage | Keep the original bill and a linked revision calculated from its terms and revised quantities. Record the alert, hold, call decision, staff member and time. Commit agreed changes and release unused stock consistently; tie any refund to the adjustment, tender and seller. | AT-07: show the revised total and difference before consent. Reopening the app or retrying the refund must not remove the hold without consent or pay twice. |
| Competing writes | Enforce allowed state transitions and uniqueness at the persistence boundary, not just by disabling a button. Atomically reserve sellable stock; serialize cancellation against packing completion. Persist enough state to recover after a provider timeout without repeating a money movement. | AT-06 and AT-10: inspect both responses **and** final reservations, order and refund effects. |
| Assignment or role change | Recheck current resource scope and project permitted response fields on every private operation, including reads from caches and queued actions. Separate historical settlement from live customer contact. | AT-13: former rider cannot read or complete the task using a saved reference after reassignment. |

## Contracts, migrations and dependencies

Read callers before changing a shared contract. Specify fields, units, allowed transitions, validation, idempotency and error semantics; check older clients and persisted records. For example, introduce a new invoice reference compatibly, migrate using recorded seller facts, verify counts and totals, then retire the old field only after callers migrate. If historical evidence is missing, report it rather than guessing an issuer. Document recovery from partial migration and whether reverting code alone is safe; rehearse on synthetic old and new records. Breaking changes and destructive migrations require owner approval.

Prefer an existing approved dependency or a small direct implementation. For a new runtime dependency compare the simplest alternative, official documentation, maintenance, security history, licence, cost and ability to replace it; obtain approval before adding it. Use the documented install and lockfile once established. Framework, formatter, linter, type checker and commands await stack selection; do not invent setup instructions.

## Review and definition of done

1. Identify the requirement, applicable acceptance case, approved scope and unresolved decisions. Explain trade-offs or concurrency invariants that are not obvious from the code.
2. Inspect the diff and callers. Confirm compatibility, scoped access, safe errors and logs, and no unrelated changes. Use the [security control/evidence pairs](SECURITY.md) for sensitive changes.
3. Exercise the actual entry point and relevant failure, retry and migration paths using the [test strategy](TESTING.md). Run configured format, lint, type, build and test checks as applicable. Report actual results and unverified paths; a prepared strategy is not a passing run.
4. Update affected contracts, decisions and progress. Include rollback or recovery evidence where relevant. Resolve launch-blocking defects; owner review and authorization for Git operations and release remain separate from a passing check.
