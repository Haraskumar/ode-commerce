# Product requirements — v1.0 draft baseline
Date: 2026-12-06 | Status: proposed for owner review

## Purpose and operating model
Hyperlocal quick-commerce in Ode, initially one warehouse and a small delivery team (two riders proposed). Customers order groceries, snacks, personal care, stationery and household essentials. Central inventory covers common products; partners supply additional items. Platform buys/resells partner items and consolidates packaging and delivery (proposed, not finalized). One shared backend, role-specific interfaces, serviceability and capacity-aware ETA. Phone/WhatsApp-assisted order entry supports adoption. Expand through configurable zones, warehouses and vendors. No guaranteed 15-minute delivery until validated.

## Pilot requirements
| ID | Requirement | Acceptance baseline |
|---|---|---|
| CUS-01 | Browse, search, categories, product variants, MRP/price, availability, images | Guest can browse; multilingual names/search; no internal cost exposure |
| CUS-02 | OTP authentication, profile, addresses, landmarks, delivery zones | Customer can only access own private records; non-serviceable addresses blocked at checkout |
| CUS-03 | Cart, coupons, delivery fees, substitution preferences, checkout | Server validates price, quantity, stock and serviceability; total disclosed |
| CUS-04 | Order history, tracking, invoice, eligible cancellation, return/refund request, support | Own orders only; no unauthorized state transitions |
| CUS-05 | Product requests, basic recommendations, reorder | Rule-based suggestions use available stock and relevant products |
| ADM-01 | Product/category/SKU management, images, bulk CSV import, supplier costs, price | Privileged users only; audited changes; deactivate rather than erase history |
| ADM-02 | Inventory, purchase orders, batches, expiry, shelf locations, reservations, damages, stock audits | Concurrent purchases cannot oversell; expiry blocked; adjustments audited |
| ADM-03 | Order control, manual phone/WhatsApp entry, packing, vendor procurement, rider allocation | State machine enforced; operator identity recorded; no payment bypass |
| ADM-04 | Staff, vendor, roles, access revocation, zones, operating hours, capacity, fees | Scoped permissions; disabled accounts lose access; no hardcoded locality |
| ADM-05 | Sales, purchase costs, margin, expenses, refunds, COD/gateway/vendor reconciliation, invoice/export | Money entries traceable; sensitive data scoped; distinguish sales and net profit |
| ADM-06 | Offers, basic marketing metrics, support queue | Admin can configure approved offers; communication consent respected |
| PKG-01 | Assigned picking queue, SKU/quantity, shelf, batch/expiry, quality checks | Packer sees no unnecessary personal or financial data |
| PKG-02 | Missing stock/substitution request, vendor receiving, packaging labels, handover, returns | Cannot silently substitute; verify handover; adjustments require authorization |
| RID-01 | Approved employee login, duty, assigned orders, pickup, navigation, contact, COD amount | Only active assigned tasks and minimum required customer fields accessible |
| RID-02 | Pickup, delivery verification, failed delivery, return, own history, cash settlement | Valid transition and proof; completed customer PII removed from rider view |
| VEN-01 | Approved vendor onboarding, own catalogue, availability, agreed supply price, procurement request | Vendor sees own items only, no customer or competitor data |
| VEN-02 | Accept/reject, prep time, pickup/handover, supply invoice, settlement, disputes | Own supply records and terms only; no access to whole customer order |
| SUP-01 | Customer tickets, relevant order lookup, escalation, refund request | No unrestricted financial access or refund approval |
| PAY-01 | Gateway UPI/online payments and COD, signed verification, retry, partial/full refund | No duplicate effects; server-created amount; no raw card/UPI credentials |
| PAY-02 | Payment and settlement reconciliation | Distinct payment, refund and COD settlement states; discrepancies flagged |
| SEC-01 | Backend RBAC and ownership, MFA for privileged users, secrets, audit, backups, tests | Negative authorization tests pass; restoration demonstrated before launch |

## Access baseline
Customer: own records only; public catalogue. Delivery: assigned active deliveries, necessary contact/address and cash amount, own limited history. Packing: assigned picking/packing, internal item/shelf details, no customer address/phone or costs. Vendor: own supply tasks, prices and settlements, no customer PII. Support: ticket-related order details, limited fields, refund escalation. Manager: authorized operational scopes, restricted financial/employee privileges. Owner: authorized business administration, with audited financial actions and no bypass of payment integrity. Exact permission matrix to be reviewed at design stage; deny by default.

## Order and payment
Created → payment/stock validation → confirmed → procurement (if needed) → picking → packing → ready → rider assigned → out for delivery → delivered. Model reservation, procurement, fulfilment, payment, refund and COD settlement separately; define allowed transitions in design. Handle payment delay, failed webhooks, vendor rejection, inventory shortage, cancellations, failed delivery and returns; release stock or reconcile funds safely. Customer consent required for substitution.

## Later features (not pilot blockers)
Live GPS, automatic routing/allocation, voice search, barcode operations, scheduled delivery, loyalty/referral, masked calling, advanced analytics, demand forecasting, basket analysis and personalized ML; multi-warehouse operations when expansion requires it. Data model anticipates scopes from day one. Use data minimization and consent where applicable.

## Proposed quality targets
p95 common read API ≤500 ms under defined pilot load, 100 concurrent active sessions for initial test, 99.9% monthly service availability aspiration, daily backup with restoration test. Targets are unvalidated; agree workload and recovery objectives before launch. See SECURITY and TESTING.

## Scope exclusions / decisions
No open seller marketplace, microservices, live paid LLM recommendation dependency, or regulated products until explicitly approved and compliance verified. Business/legal/payment/vendor economics and launch geography remain open. See DECISIONS.md.
