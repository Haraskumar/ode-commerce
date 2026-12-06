# Execution roadmap
Indicative sequence; not a promise of completion dates. Work in vertical slices with validation at each gate.

| Gate | Work | Exit criteria |
|---|---|---|
| G0 | Private repo, Git, tools, documentation, decisions, pilot interviews | Repository initialized; requirements reviewed; open issues tracked |
| G1 | Architecture, stack, schema, API contracts, threat model, UX flows | Owner-approved ADRs; testable scope; cost estimates |
| G2 | Project scaffold, CI, environments, migrations, auth and RBAC | Build and tests pass; isolated environments; denied cross-role access |
| G3 | Catalogue, inventory, admin, customer browse/cart | SKU CRUD, reservations and negative tests pass |
| G4 | First end-to-end COD order: checkout → packing → rider → delivery → reconciliation | Synthetic order completes; failure/retry and concurrent stock tests pass |
| G5 | Partner procurement, support, payment sandbox, refund, invoice, reports | Mixed-source order and sandbox payments/refunds verified |
| G6 | UI polish, assisted ordering, basic recommendations, notifications | Accessibility, low-bandwidth and device tests; owner acceptance |
| G7 | Staging, security review, backups, deployment and operational readiness | All release blockers closed; compliance and business readiness checked |
| G8 | Limited Ode pilot, real feedback, operational metrics | Launch only with explicit owner approval; monitor incidents and economics |

Parallel business track: interview households and shopkeepers; validate demand and order channels; obtain procurement prices; calculate order contribution after labour, fuel, packaging, wastage, payment and refunds; define service zones, legal registrations and vendor terms. Avoid committing to major fixed costs before validation.
