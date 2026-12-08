# **Independent Application Security Review — ODE Commerce MVP**

**Scope and repository state:** Read-only review of the planning baseline and uncommitted working-tree changes (`AGENTS.md`, `README.md`, `docs/PRD.md`, `docs/DECISIONS.md`, `docs/ARCHITECTURE.md`, `docs/DATABASE_SCHEMA.md`, `docs/PERMISSIONS.md`, `docs/SECURITY.md`, `docs/THREAT_MODEL.md`, `docs/TESTING.md`, `docs/ENGINEERING_STANDARDS.md`, `docs/ROADMAP.md`, plus untracked `docs/ODE-Database-Design-Review.md` and `docs/adr/0001`–`0004`; no application code or SQL migrations exist yet, and no files were modified).

**Claimed vs. actual implementation status:** The current working-tree drafts accurately disclaim implementation status (`planning`, `proposed`, `not implemented or tested`) and do **not** claim runtime controls are built. The only unsubstantiated review/traceability gap is that `docs/ODE-Database-Design-Review.md`, `docs/DATABASE_SCHEMA.md`, and `docs/THREAT_MODEL.md` rely on external/earlier `"Astra"` and `"Hydrogen"` review artifacts that are absent from the repository, while `docs/PROGRESS.md` and `docs/BACKLOG.md` were not updated to reflect `G0` changes.

---

## **Confirmed Findings**

### **F-01 · Critical · Phone-only identity enables recycled-SIM account takeover, restriction evasion via deletion, and unmodeled privileged MFA**

- **Justification:** An attacker with a recycled phone number or compromised single factor can take over customer wallets, order history, active delivery OTPs, or staff `principal` accounts, and restricted customers can reset bans via self-deletion.
- **Locations & Evidence:**     &#x20;
  - DATABASE_SCHEMA.md, DATABASE_SCHEMA.md, DATABASE_SCHEMA.md: `principal` stores only `phone_lookup:H?, phone_cipher:X?, state:S` (`U verified non-null lookup`). Verification resolves the unique `principal` by phone number. Deletion erases/clears contact fields. No MFA credential/factor table or `staff_grant` MFA-requirement field exists.
  - THREAT_MODEL.md (`TM-04`): Observable check assumes `"a flagged number dispute"` already exists before login (`"In a flagged number dispute, new OTP alone cannot transfer history/credit or reveal active proof"`).
  - PRD.md, PRD.md, PRD.md: Profile settings include `account-deletion requests`; `Suspension` and `Prepaid only` bind to the verified identity (`account_rule` on `customer_id`). Privileged accounts require MFA.
  - SECURITY.md, SECURITY.md, PERMISSIONS.md, 0004-identity-sessions.md: `P07 Manager` specifies `"MFA as applicable"`; `P08 Owner` requires `"Privileged MFA"`; `session_record` has only `assurance:S`.
- **Concrete Attack / Failure Scenarios:**     &#x20;
  1. *Silent SIM recycling:* Telecom operators reassign inactive prepaid numbers. The new subscriber opens ODE, verifies normally with OTP (no prior dispute exists!), and inherits the prior customer's wallet balance, seller bills, and any open order/delivery OTP — or worse, a staff member's `principal` if staff login uses the same phone OTP flow.
  2. *Ban/restriction reset via deletion:* A customer restricted with `prepaid_only` or `suspended` submits an account-deletion request that nulls `phone_lookup` on `principal`, then immediately re-verifies the same mobile number to obtain a fresh, unrestricted `customer` record.
  3. *Missing second factor for staff:* Without a separate credential/factor model (TOTP/WebAuthn + password, distinct from SMS OTP to the same phone), privileged MFA cannot be enforced, and `as applicable` leaves `Manager`, `Support`, `Partner`, `Packer`, and `Rider` MFA status undefined.
- **Recommended Correction & Enforcement:**     &#x20;
  - **Identity & Data Layer (`DATABASE_SCHEMA.md`, `ADR-0004`, `PERMISSIONS.md`):**     &#x20;
    - Add a dedicated `mfa_credential` table (or factor mapping) for privileged roles (`Owner`, `Manager`, and any role handling money/approvals such as `Support`), explicitly define which roles require non-SMS MFA, enforce `session_record.assurance` checks on privileged commands, and require MFA challenge + session rotation on privilege grant.
    - Keep an encrypted/keyed-HMAC `restriction_anchor` (independent of deletable profile/contact fields, retained per `D08a` policy) so an account with active `account_rule` restrictions cannot clear restrictions by self-deleting and re-verifying the same number.
    - For recycled-number mitigation in the pilot: avoid auto-merging new-device OTP logins into dormant/wallet-bearing accounts if suspicious signals exist, send out-of-band/last-session notification on new-device logins, require secondary verification (e.g., recent order/address check or support review) before unlocking stored wallet/saved addresses when a number has been inactive beyond a defined window or flagged, and never use phone-only OTP without MFA for staff accounts.
- **Verification:** Negative tests for (a) restricted user deleting account and re-registering with the same number (must preserve active restriction or block re-registration), (b) staff session with `assurance='otp'` calling a Manager/Owner action (must fail with 401/403 step-up required), and (c) flagged/reclaimed number attempt unable to access prior wallet/orders without recovery approval.
- **Blocking Status:** **Blocks `G2` identity/auth implementation and real-user launch** (does not block synthetic `M1` COD checkout).

---

### **F-02 · Critical · Zero-upfront COD and free 24-hour delivery enable inventory and slot starvation**

- **Justification:** An unprivileged user (or competitor) with one SIM can exhaust all godown stock (`lot.held`) and delivery capacity (`slot.booked`) across Ode at zero financial cost.
- **Locations & Evidence:**     &#x20;
  - PRD.md: `"There is no pilot minimum basket specified."` `"Within 24 hours | Any eligible subtotal, including zero | ₹0"`.
  - DATABASE_SCHEMA.md, DATABASE_SCHEMA.md, DATABASE_SCHEMA.md: Submitting a COD order immediately increments `slot.booked`, sets `lot.held` on own stock, and creates `partner_request`s without requiring prepayment.
  - PRD.md & THREAT_MODEL.md: Account restrictions require reactive manual manager review; `THREAT_MODEL.md` (`TM-03`, `TM-14`) contains no scenario for COD/slot exhaustion.
- **Concrete Attack / Failure Scenario:** Using a single verified mobile number, a malicious actor submits 25 small ₹10–₹20 COD orders on the 24-hour free window across scarce SKUs (`lot.held` hits `cleared`) and fills `slot.capacity` for the day (`2 riders`). Real Ode households see everything sold out and no delivery slots available, while partner shops waste time preparing rejected/fake orders.
- **Recommended Correction & Enforcement:**     &#x20;
  - **Orders & Policy Layer (`PRD.md`, `DATABASE_SCHEMA.md`, `THREAT_MODEL.md`):** Add a pilot abuse row in `THREAT_MODEL.md` and enforce server-side per-customer active-unfulfilled-COD-order limits (e.g., max active open COD orders and/or outstanding unpaid COD paise cap) and per-zone/customer submission velocity throttling inside checkout under the `C` (customer) lock, plus a manager kill-switch to require prepayment on suspicious burst patterns.
- **Verification:** Integration test where one synthetic customer submits concurrent/sequential COD orders past the configured open-COD limit; verify the excess request fails cleanly (`409`/`429`) with zero `slot.booked` or `lot.held` mutations.
- **Blocking Status:** **Blocks real-user launch** (can be omitted from synthetic `M1` fixture if tracked for `G4`/live launch).

---

### **F-03 · High · Cross-zone, single-godown, partner-pricing, and direct-shortage scoping gaps break authorization contracts**

- **Justification:** Multiple role boundaries documented as mandatory in `PRD.md`, `PERMISSIONS.md`, and `SECURITY.md` cannot be enforced as written in `DATABASE_SCHEMA.md`, creating both cross-zone/cross-seller tampering vectors and workflow deadlocks.
- **Locations & Evidence:**     &#x20;
  - PERMISSIONS.md (`P03`, `P04`, `P07`) and SECURITY.md: `P07 Manager` is scoped to `"Authorized site/zone catalogue, stock, fee flags, assignments..."` and `"No ... impersonated seller issuance"`; `SECURITY.md` requires testing `"independently scoped managers"`. `P04 Packer` requires `"Site AND current assignment"`.
  - DATABASE_SCHEMA.md, DATABASE_SCHEMA.md, DATABASE_SCHEMA.md:     &#x20;
    1. `staff_grant` specifies `"Vendor requires seller, packer site, area manager zone. Absent scope is not a wildcard."` Yet `product` (line 115), `sku` (line 116), `offer` (line 117), `policy` (line 114), `account_rule` (line 112), and `service_case` (`order_id IS NULL` for product requests, line 136) have **no `zone_id` or `site_id`**.
    2. `site` (line 110) has a single `zone_id`, with no `site_zone` mapping for **one godown** (PRD.md) serving multiple activated Ode zones.
    3. `offer` (line 117) has `"Manager and own shop"`, where `P03` Partner cannot set prices (`PERMISSIONS.md` line 11), while `P07` Manager has no restriction to `seller_id = ODE` when editing `offer.unit_paise` or `listed`.
    4. `packing` (line 145) for a direct partner order uses `site_id = Shop A`, yet on a direct-order shortage (PRD.md, ARCHITECTURE.md) a godown packer (`P04`) is assigned the exception, failing `P04`'s `"Site AND current assignment"` check. Meanwhile `service_case` shares `owner_id` across `P04` shortage calls and `P06` support/refund tickets without `kind` role isolation.
    5. `staff_grant` omits required scope dimensions for `Support` (`P06`) and `Rider` (`P05`).
- **Concrete Attack / Failure Scenarios:**     &#x20;
  - *Cross-zone tampering:* Zone A Manager alters global `offer.fee_eligible` or `product`/`sku`/`account_rule` affecting Zone B customers, OR is locked out of all product requests (`service_case` has no `zone_id`).
  - *Partner price override:* Manager modifies `offer.unit_paise` on Shop A's SKU without authorization, causing Shop A's bill to mismatch customer checkout.
  - *Cross-kind case leakage:* A packer assigned via `service_case.owner_id` or missing `kind` check accesses support/return/refund details outside shortage exceptions, or is blocked from direct-order shortages because `packing.site_id` is Shop A.
- **Recommended Correction & Enforcement:**     &#x20;
  - **Schema & Permissions (`DATABASE_SCHEMA.md`, `PERMISSIONS.md`):**     &#x20;
    1. Clarify which masters are **global/owner-managed** (`product`, `sku`, `policy`, `account_rule`) vs **site/seller/zone-scoped** (`offer` via `site_service_zone` or `zone_id` if zone pricing/catalogue differs; `service_case` must carry `zone_id` when `order_id IS NULL` for `product_request`).
    2. Add a `site_service_zone (site_id, zone_id)` relation so one godown `site` can validly serve multiple `zone`s without failing site-zone checks.
    3. Separate `P07` authority cleanly: Manager edits ODE offers (`seller.kind = 'ode'`) and platform policy flags (`fee_eligible`, `credit_eligible`); define explicitly whether Partner (`P03`) or Manager (under contract) sets partner `unit_paise`, and enforce `seller_id` equality on partner writes.
    4. Scope `P04` shortage access strictly to `(service_case.kind = 'shortage' AND service_case.owner_id = principal_id)` (independent of `packing.site_id` for direct-order exceptions), and restrict `P06` Support strictly to support/return/product-request kinds (`kind != 'shortage'` or explicit support scope) plus explicit `zone_id`/assignment rules in `staff_grant` for `Support` and `Rider`.
- **Verification:** Add positive/negative API + DB scope tests for Manager Zone A vs Zone B (on zones, product requests, stock, slots), Manager attempting to change Partner A's `unit_paise`, Packer accessing direct shortage vs unrelated support ticket, and Support accessing shortage cases.
- **Blocking Status:** **Blocks `G2`/`G3`/`G5` staff and partner implementation** (does not block `M1` customer COD fixture).

---

### **F-04 · High · Refund, credit-note, and ODE-credit constraints conflict with self-service cancel, excess UPI, and split adjustments**

- **Justification:** Mandatory financial invariants in `DATABASE_SCHEMA.md` break non-case refunds (self-service cancellation, excess/late UPI) and rely on prose rather than structural guards to prevent cross-seller credit leakage and double refunds/double invoicing across revisions.
- **Locations & Evidence:**     &#x20;
  - DATABASE_SCHEMA.md, DATABASE_SCHEMA.md: `refund_part` mandates `case_id>service_case` and `revision_id>revision` (both non-null), and line 204 requires `"Pending + settled parts must not exceed case limit or refundable original receipts"`. Yet ordinary pre-pack cancellation (PRD.md, `AT-10`) and duplicate/late UPI receipts (DATABASE_SCHEMA.md, `AT-08`) happen **without a `service_case`** (and unapplied excess receipts are outside any `revision` charge).
  - DATABASE_SCHEMA.md: `remedy_line` keys `(case_id, original_charge_id)` and nonnegative `remedy_paise:M`. In a shortage revision (`R1 -> R2`), `R2` creates new `charge` IDs for remaining lines; a subsequent post-delivery return against `R2`'s `charge_id` is not guarded against `R1`'s `charge_id` for the same `order_line`, and fee increases (`₹109 -> ₹118`, PRD.md) cannot be cleanly represented as a nonnegative `remedy_paise` ceiling or settled under prepaid-only restrictions without guarding `packing` release on actual extra-payment receipt.
  - DATABASE_SCHEMA.md, PERMISSIONS.md, ODE-Database-Design-Review\.md: `invoice` / `invoice_item` lacks a link to `remedy_line` for credit notes, lacks a structural guard against re-billing unchanged lines across revisions or duplicate fee-invoice publication, and lacks an `issued_by_principal_id` / `issuance_channel` field to differentiate partner-issued bills from manager-linked partner bills (`PERMISSIONS.md` line 15 forbids `"impersonated seller issuance"` while allowing `"link partner-issued bills"`).
  - DATABASE_SCHEMA.md, DATABASE_SCHEMA.md, DATABASE_SCHEMA.md, DATABASE_SCHEMA.md: `"No credit allocation to partner goods or an unassigned fee"` has no structural DB/table check preventing `offer.credit_eligible = true` on a partner SKU or preventing a `wallet` `tender` from allocating to `credit_ok = false` or `fee` charges.
- **Concrete Attack / Failure Scenarios:**     &#x20;
  - *Bypass or crash on auto-refunds:* Implementing `refund_part` with non-null `case_id` forces self-service cancel or excess-UPI reconciliation to auto-create pre-approved `service_case` rows, weakening the `P06`/`P07` request-vs-approval boundary, or causes cancellations/excess refunds to fail.
  - *Cross-revision double refund / double billing:* A post-delivery return references `R2`'s `charge_id` after `R1` already adjusted `order_line`, or a partner bills unchanged goods on both `R1` and `R2`.
  - *Unauthorized ODE-wallet subsidy:* Misconfigured `offer.credit_eligible = true` on a partner SKU lets a customer spend ODE closed-wallet credit on partner goods, violating `D02a` and RBI PPI closed-system constraints (PRD.md).
- **Recommended Correction & Enforcement:**     &#x20;
  - Make `refund_part.case_id` nullable with an explicit `refund_basis` (`'service_case' | 'order_cancellation' | 'revision_shortage' | 'unapplied_receipt'`), enforcing non-null `case_id` exclusively for `'service_case'` and bounding refunds by `(receipt.received_paise - sum(active/settled refund_parts on receipt))` plus basis-specific caps.
  - Track cumulative refunded/credited quantities against **`order_line_id`** (not just `original_charge_id`) and enforce cumulative billed quantity per `(order_line_id)` and `(revision_id, charge_id)` across invoices.
  - Add `actor_id` + `issuance_channel` (`partner_portal` vs `manager_linked`) on `invoice` so manager-linked paper bills remain auditable and distinct from direct partner portal issuance.
  - Enforce in DB constraints + service layer: `offer.credit_eligible = false` unless `seller.kind = 'ode'`, `charge.credit_ok = false` when `kind = 'fee'`, and `allocation` checks `tender.method != 'wallet' OR charge.credit_ok = true`.
  - For fee-driven increases (`₹109 -> ₹118`), keep `packing` release blocked until the incremental `tender` is either verified-paid (mandatory when `prepaid_only` is active) or expressly agreed as allowed COD.
- **Verification:** Negative tests for (a) setting `offer.credit_eligible = true` for Partner A, (b) allocating wallet tender to a fee or partner charge, (c) double-billing an unchanged line across `R1`/`R2`, (d) double-refunding via `R1` + `R2` `charge_id`s, and (e) attempting release of a `₹109 -> ₹118` shortage on a `prepaid_only` account before `₹9` UPI receipt is verified.
- **Blocking Status:** **Blocks `G5` / `M4`–`M5` implementation and real-money launch** (does not block `M1` COD own-stock slice).

---

### **F-05 · High · `delivery_code` recovery/lockout gaps, premature doorstep cash collection, and paid hold expiry risks**

- **Justification:** Missing `delivery_code` access denials, indefinite ciphertext retention on failed/expired codes, undefined lockout/reissue rules, and premature cash/unprotected paid reservations expose orders to fraudulent delivery completion, cash-liability disputes, and oversold paid baskets.
- **Locations & Evidence:**     &#x20;
  - DATABASE_SCHEMA.md: `delivery_code` stores recoverable ciphertext `protected_code:X?` and states `"Verified customer only may retrieve recoverable code. Bound attempts, expire or consume at valid handover; erase ciphertext afterward."` No TTL, attempt limit, or reissue authority is defined; erasure is specified only at handover (not expiry/cancellation/reissue).
  - PERMISSIONS.md: `P05` Rider explicitly bars `"customer-code retrieval"`; `P04` Packer, `P06` Support, `P07` Manager, and `P08` Owner lack explicit denial of `delivery_code` retrieval.
  - DATABASE_SCHEMA.md, DATABASE_SCHEMA.md, SECURITY.md: `DATABASE_SCHEMA.md` allows committing cash `receipt` even when delivery OTP fails and contemplates `"separately evidenced, receipt-linked refund"` for cash handed back at the doorstep; `SECURITY.md` notes that until approved, liability remains open for manager review.
  - DATABASE_SCHEMA.md, DATABASE_SCHEMA.md, ARCHITECTURE.md: `reservation.expires_at` applies to holds, while `purchase.state` has no `'expired'` state and no explicit guard prohibits expiring godown `lot.held` reservations after prepaid UPI `receipt` is verified while a partner line is still pending/timed out.
- **Concrete Attack / Failure Scenarios:**     &#x20;
  1. *Staff-rider OTP collusion or brute force:* If Support/Manager order views expose `protected_code`, or if `delivery_code.attempts` is unbounded or rider-resettable, a rider can mark goods delivered without customer presence or brute-force a 4-digit code.
  2. *Doorstep cash-return fraud:* A rider collects ₹130 COD, intentionally enters a wrong OTP, and records a self-attested "cash returned to customer" entry to wipe their `₹130` cash liability while keeping the cash.
  3. *Paid stock loss:* Customer prepays ₹260 for ODE + Shop A; Shop A ignores `partner_request` past `expires_at`; expiry worker releases the ODE godown reservation while the order stays unpaid-of-partner/pending, allowing another buyer to take the paid ODE stock.
- **Recommended Correction & Enforcement:**     &#x20;
  - **Permissions & Delivery Service (`PERMISSIONS.md`, `DATABASE_SCHEMA.md`):**     &#x20;
    - Explicitly deny `delivery_code` retrieval to `P03`, `P04`, `P05`, `P06`, `P07`, `P08`, and `P10` (`P02` owner only); erase `protected_code` on handover, cancellation, expiry, and reissue; define code length (e.g., 6 digits or rate-limited 4–6 digits with max 5 attempts per generation), TTL, and **customer-initiated / verified-support-reissued** (never rider-initiated) code regeneration.
    - Enforce UI + API workflow order: verify delivery OTP **before** recording COD cash collection; if cash was physically collected before failure, **forbid rider-recorded cash return** for the pilot (keep liability open on the rider until physical cash handover to Manager `P07` or a manager-verified customer cash-return flow).
    - Separate **unpaid checkout hold expiry** (short TTL for `state='received'` with `paid_paise = 0` and no pending UPI attempt) from **paid orders** (never expire godown `reservation`s once a prepaid `receipt` exists; transition partner timeout to shortage `service_case` hold).
- **Verification:** Negative tests verifying (a) Manager/Support/Packer/Rider `GET` endpoints never return `delivery_code`, (b) N+1 wrong OTP attempts lock the generation and block rider reissue, (c) expired/cancelled `delivery_code` has `protected_code = NULL`, (d) rider cannot clear own `receipt` cash liability, and (e) expiry worker does not release godown `reservation` on a paid mixed order.
- **Blocking Status:** **Blocks `G4` (delivery/cash) and `G5` (prepaid mixed orders)** (does not block `M1`).

---

### **F-06 · High · Missing client-runtime, same-origin portal isolation, guest-cart, and uploaded-bill threats in `THREAT_MODEL.md`**

- **Justification:** Real attack surfaces explicitly introduced by `ADR-0002`, `ARCHITECTURE.md`, and `PRD.md`—Android WebView/deep-link flows, shared-origin staff/customer portals, guest cart secrets, and uploaded PDF/image bills—lack threat-model coverage and concrete client/HTTP defenses.
- **Locations & Evidence:**     &#x20;
  - 0002-client-runtime.md: Proposes React/TypeScript + Capacitor Android (WebView) or TWA, including switching out to an external UPI payment app and returning to the order.
  - ARCHITECTURE.md: `"one app process (website, portals, API, callback ingress)"`.
  - DATABASE_SCHEMA.md, DATABASE_SCHEMA.md: `cart` uses `guest_digest:H?`, allows multiple open customer carts (`"does not imply a one-open-cart rule"`), and ARCHITECTURE.md shows `"cartId":"cart-demo"`.
  - SECURITY.md, SECURITY.md, SECURITY.md: Mentions output escaping, file type/size checks, and cookie CSRF, without addressing WebView/deep-link security, cross-portal origin/XSS isolation, or active-content HTTP headers on downloads.
  - THREAT_MODEL.md: Omits all of these scenarios (as well as DLT/Indian-number validation for SMS pumping).
- **Concrete Attack / Failure Scenarios:**     &#x20;
  1. *Deep-link / WebView hijack:* A malicious Android app intercepts a custom URL scheme used for UPI return, or a Capacitor WebView misconfiguration (`allowBackup=true`, cleartext HTTP, permissive navigation) leaks session tokens or renders untrusted links inside the privileged app bridge.
  2. *Cross-portal XSS escalation:* Because customer web and staff/admin portals share one app process/origin, stored XSS in a product request, address/delivery note, or SVG/PDF upload viewed by a manager executes with Manager/Owner cookies/permissions.
  3. *Guest cart takeover / multi-cart crash:* If `cartId` alone acts as bearer capability or `guest_digest` has weak entropy, another user reads/modifies the guest cart; on cross-channel login (`cart1` on web, `cart2` on app), naive `WHERE customer_id = ? AND state = 'open'` lookup either crashes (`MultipleObjectsReturned`) or leaks/overwrites items.
  4. *SMS pumping / budget exhaustion:* Allowing unrestricted country codes or unvalidated phone formats on `login_challenge` drains pilot SMS funds via international/premium pumping.
- **Recommended Correction & Enforcement:**     &#x20;
  - **Threat Model & API/Client Design (`THREAT_MODEL.md`, `API_SPEC.md`, `ADR-0002`):**     &#x20;
    - Add client/web threats to `THREAT_MODEL.md`: require verified HTTPS Android App Links (`assetlinks.json`), `allowBackup="false"`, disabled WebView file/content access, strict external-URL opening, and never trusting intent-return query parameters for payment/auth state; enforce `+91` Indian 10-digit mobile validation on `login_challenge` for the Ode pilot.
    - Serve private bill downloads with `Content-Disposition: attachment`, `X-Content-Type-Options: nosniff`, `Cache-Control: no-store`, and strict CSP (`sandbox`), or serve uploads from a separate static/download origin without session cookies; separate staff portals onto a distinct subdomain/origin (or strict CSP + non-shared cookie path/session separation) from customer web; require explicit `Authorization: Bearer` vs `Cookie + CSRF` separation on API routes.
    - Require CSPRNG >=128-bit `guest_token` (stored hashed as `guest_digest`) separate from `cart_id`, and specify exact multi-open-cart API selection (`cart_id` scoped by `customer_id`).
- **Verification:** Check Android manifest/Capacitor config & Digital Asset Links in `ADR-0002` prototype; automated tests for security response headers (`CSP`, `nosniff`, `Content-Disposition: attachment`) on bill downloads, rejected non-`+91` OTP requests, and two open carts on one customer across web/app.
- **Blocking Status:** **Blocks `G1` client/API architecture sign-off and `G2`/`G6` launch surfaces** (does not block backend `M1` synthetic checkout).

---

### **F-07 · High · Broken links between `THREAT_MODEL.md`, `SECURITY.md`, `TESTING.md`, and `DATABASE_SCHEMA.md` leave controls untestable**

- **Justification:** Critical controls documented in `SECURITY.md` have no test specification in `TESTING.md` and no numeric or policy-referenced pass criteria, while gate labels conflict across documents—creating a false sense of test coverage.
- **Locations & Evidence:**     &#x20;
  - SECURITY.md maps `TM-01/04/13/14` to CSRF validation, CORS origin checks, cookie flags (`Secure`, `HttpOnly`, `SameSite`), mobile OS token storage, cross-resend OTP attempt caps, per-identity/origin/device/service-wide send budgets, and OTP-outage cart survival. None of these appear in THREAT_MODEL.md observable checks or TESTING.md (`AT-01`–`AT-16`).
  - PRD.md and TESTING.md (`AT-13`) test only Customer A vs B, Partner A vs B, Rider reassignment, and Packer shortage call; yet SECURITY.md and THREAT_MODEL.md, THREAT_MODEL.md cite `AT-13` for Manager cross-zone denials, Support ticket self-assignment/limit escalation, and Owner privilege revocation (`P08`).
  - THREAT_MODEL.md gates `TM-14` (input validation/DoS/error leakage) as `Feature` and `TM-15` (secrets/lockfiles/DB audit immutability) as `Live`, contradicting SECURITY.md, SECURITY.md, SECURITY.md (`M1` and `"Before first build/dependency"`).
  - SECURITY.md checks `"Verify ordinary staff cannot rewrite audit history"` (API level), whereas SECURITY.md and THREAT_MODEL.md require verifying the **DB runtime role** cannot alter `audit_event`.
- **Concrete Failure Scenario:** An implementer executes `AT-01`–`AT-16` as written in `TESTING.md` and ships to pilot with missing CSRF protection, missing OTP send budgets, unprotected cross-zone manager exports, writable `audit_event` rows under the DB runtime role, and unvalidated `M1` error diagnostics—while the release checklist appears green.
- **Recommended Correction & Enforcement:**     &#x20;
  - Create an explicit **Security Verification Matrix** (in `TESTING.md` or `SECURITY.md`) with dedicated `SEC-*` test IDs for items not covered by `AT-01`–`AT-16` (CSRF/CORS/cookie flags, OTP rate/attempt bounds, OTP outage, Manager cross-zone, Support ticket bounds, Owner grant revocation, DB runtime `UPDATE/DELETE audit_event` denial, unexpected-field mass-assignment rejection).
  - Align gate labels in `THREAT_MODEL.md` with `SECURITY.md` so schema/field validation, non-disclosing errors (`TM-14`), lockfiles, secret hygiene, and append-only DB audit role (`TM-15`) apply from **`M1` / `G2`**, not `Live`.
  - Define concrete numeric pilot thresholds (in `DECISIONS.md` / `API_SPEC.md`) before `G2`/`G3` so `"sustained requests bounded"` and `"oversized bill"` become deterministic pass/fail tests.
- **Verification:** Traceability audit confirming every `TM-01`..`TM-16` and `P01`..`P10` maps 1:1 to a named enforcement handler/DB guard and a concrete automated test ID (`AT-*` or `SEC-*`).
- **Blocking Status:** **Blocks `G1` design sign-off** (M1-applicable links—input validation, non-disclosing errors, unexpected-field rejection—block `M1` implementation).

---

### **F-08 · High · `M1` contract discrepancies, `login_challenge` gaps, concurrency lock-order conflict, and lot-expiry edge cases**

- **Justification:** Direct technical mismatches between `PERMISSIONS.md`, `ARCHITECTURE.md`, and `DATABASE_SCHEMA.md` affect `M1` checkout validation, OTP resend resistance, transactional deadlock safety, and perishable stock allocation.
- **Locations & Evidence:**     &#x20;
  1. *`M1` quote contract mismatch:* PERMISSIONS.md requires `"quote reference/version"` and `"Derive cart, terms and site from the owned quote"`; ARCHITECTURE.md uses `{"quoteId":"q-demo","revision":2}`; yet DATABASE_SCHEMA.md `quote` has only `cart_version` (no quote `version`/`revision`), while line 258 requires **revalidating** live terms/pricing, and M1 matrix line 274–282 omits checks for `quote.cart_version == cart.version`, `account_rule` restrictions, `slot.ends_at > now()` / IST operating hours (`06:00–22:00`), and unexpected-field rejection tests.
  2. *`command_result` concurrency & replay:* DATABASE_SCHEMA.md, DATABASE_SCHEMA.md uses `U(actor_id, operation, client_key)` at lock rank `K`, without scoping `operation` to `resource_id` for order-specific commands (`cancel`, `confirm-delivery`), without specifying `23505` unique-conflict handling if two concurrent retries hit `K` before commit, and without distinguishing `suspended` customer retrieving an *already-committed* order (PRD.md) from `disabled` principal denied replay (PERMISSIONS.md).
  3. *`login_challenge` omits purpose & generation:* DATABASE_SCHEMA.md has `(phone_lookup, verifier, expires_at, attempts, consumed_at)` with no `purpose`, no `generation` / `superseded_at`, and no origin/device rate-tracking columns—contradicting SECURITY.md (`"separate purposes and generations; bound attempts across resends"`).
  4. *Lock-order reversal:* DATABASE_SCHEMA.md orders `C (customer)` -> `P (order)` -> `finance parents`, whereas line 204 (`Refund and wallet`) locks `order/case` (`P`) first and then modifies customer wallet balance under `customer lock` (`C`).
  5. *`audit_event` completeness:* DATABASE_SCHEMA.md lacks `before_ref`/`after_ref` (SECURITY.md), lacks `actor_kind` to constrain nullable `actor_id`, and lacks indexes for non-order audits (`staff_grant`, `account_rule`, `policy`, `cash_handover`).
  6. *Route switching & lot expiry:* DATABASE_SCHEMA.md, DATABASE_SCHEMA.md defines no transition rule when a shortage revision changes a consolidated 2-item shop order to 1 item (or vice versa); line 198 compares `lot.expiry` to today (`Asia/Kolkata`) rather than the slot's delivery date, allowing next-day flexible orders to reserve stock expiring tonight.
- **Concrete Attack / Failure Scenarios:**     &#x20;
  - *Stale-term / after-hours checkout:* Customer generates a quote at 21:50 IST or before a price/restriction update and submits after 22:00 IST or after editing cart (`cart_version` mismatch), purchasing at expired slot/terms.
  - *OTP resend brute force / cross-purpose replay:* User resends OTP 5 times without invalidating prior challenges or tracking cumulative attempts; or uses a login OTP on a sensitive phone-change/deletion endpoint.
  - *Key-reuse across orders:* Calling `POST /v1/orders/o-2/cancel` with a `client_key` previously used on `o-1` returns `o-1`'s cancelled status without cancelling `o-2`.
- **Recommended Correction & Enforcement:**     &#x20;
  - Align `M1` API/schema contract before `M1` implementation: remove `revision` ambiguity on `quote` (use immutable `quote_id` + explicit live revalidation of `cart.version`, `offer` price/eligibility/listing, `account_rule`, `slot.ends_at > now()`, and IST operating hours), add unexpected-field rejection (`400`/`422`) to M1 tests, include `resource_id` in `command_result` key/digest, and document the `K`-rank `23505` concurrent claim/replay path.
  - Add `purpose` and `generation`/`superseded_at` to `login_challenge`; fix wallet-refund lock acquisition to acquire `C` before `P` (or document deadlock-retry scope consistently); require `lot.expiry >= expected_delivery_date(IST)`; define `before_ref`/`after_ref`, `actor_kind`, and non-order indexes on `audit_event`; disallow route flip from `consolidated` to `direct` once any item is picked up.
- **Verification:** `M1` integration tests for unexpected payload fields, modified `cart_version`, changed `offer.unit_paise` after quote, expired slot/closed hours, and concurrent duplicate `client_key` requests; `G2`/`G4`/`G5` tests for OTP purpose mismatch, resend invalidation, and next-day slot lot-expiry boundary.
- **Blocking Status:** Items (1) and (2) **block `M1` checkout implementation**; items (3)–(6) block `G2`/`G4`/`G5`.

---

### **F-09 · Medium · Pilot-disproportionate security proposals and untestable operational assumptions**

- **Justification:** Several proposed technical controls add substantial operational fragility and cost for a single-developer, one-household pilot without commensurate security gain, while two operational controls assume capabilities (`masked call bridging`, `zero offline rider cache`) that conflict with the pilot's unchosen providers and weak-signal environment.
- **Locations & Evidence:**     &#x20;
  - SECURITY.md, ARCHITECTURE.md, ARCHITECTURE.md, DATABASE_SCHEMA.md: Malware scanning + quarantine bucket + `scan_state` pipeline for partner bill uploads.
  - DATABASE_SCHEMA.md, DATABASE_SCHEMA.md, DATABASE_SCHEMA.md, DATABASE_SCHEMA.md, ODE-Database-Design-Review\.md: Per-field application encryption (`phone_cipher`, `address_cipher`, `detail_cipher`) with versioned key-rotation migrations, cryptographic erasure, and `"external tombstone service"`.
  - DATABASE_SCHEMA.md vs ARCHITECTURE.md: 6 separate PostgreSQL roles (including separate `callback ingress` and `worker` DB credentials) inside a single-process monolith.
  - PERMISSIONS.md (`P04`), SECURITY.md, TESTING.md (`AT-13`) vs ARCHITECTURE.md, PRD.md, PRD.md: Packer `"contact action"` vs `"manager connects the assigned packer to the customer"` without an approved telephony-masking vendor (`D05`); packer parcel-labeling (`PRD.md` line 128) vs hidden residential address.
  - SECURITY.md vs PRD.md, PRD.md, PRD.md: Forbidding any offline rider contact persistence conflicts with weak-signal doorstep operation, while completed-history redaction specifies removing `"contact"` without explicitly redacting residential street address/landmark.
- **Concrete Failure Scenario:** A solo developer spends weeks building ClamAV quarantine queues, envelope key-rotation/tombstone pipelines, and 6 DB credential pools while leaving actual pilot risks (phone-only staff auth, COD spam, or invoice attachment headers) unaddressed; or a packer cannot call a shortage customer without exposing the raw phone number.
- **Recommended Correction & Enforcement:**     &#x20;
  - *Invoices:* Prefer portal-generated seller bills (`PRD.md` line 92); if file uploads are needed, restrict to JPEG/PNG/WebP re-encoded server-side (or strict magic-byte-checked, size-bounded PDF served with `Content-Disposition: attachment`, `nosniff`, and isolated/sandboxed headers) — drop async malware-scan infrastructure for the pilot.
  - *Encryption & Deletion:* Use managed PostgreSQL disk/backup encryption + TLS + keyed-HMAC `phone_lookup` (and optionally short-lived encrypted `delivery_code.protected_code`); execute deletion via direct field nullification/pseudonymization + a simple DB/backup deletion-replay log rather than per-field crypto-erasure or an external tombstone service.
  - *DB Roles:* Use 3 DB roles for the monolith pilot: `migration_owner`, `app_runtime` (with `UPDATE/DELETE` revoked on `audit_event` and immutable ledger tables), and `readonly_reporting/backup`.
  - *Packer Call & Rider Cache:* Clarify pilot shortage calls (either manager dials physically and hands off/conferences — removing the software `"contact action"` — OR select a masked-call provider under `D05`) and define non-PII parcel labels (`order reference + zone/area code`). For rider offline handling, allow volatile in-memory / short-lived active-task display cleared on logout/reassignment/completion (not indefinite offline storage), and explicitly strip **both phone and street address/landmark** from completed rider history.
- **Verification:** Confirm simplified designs in `G1` ADR updates; test label contents (`P04`), completed rider history projection (`P05`), and `app_runtime` DB permissions.
- **Blocking Status:** Can be simplified during **`G1` design** before `G2`/`G4`/`G5` implementation (does not block `M1`).

---

### **F-10 · Medium · Unbacked review references, stale progress docs, and missing coupon redemption concurrency guards**

- **Justification:** Repository governance records are partially out of sync with the working tree, design docs reference missing external reviews, and PRD-scoped checkout coupons have no schema/concurrency design.
- **Locations & Evidence:**     &#x20;
  - ODE-Database-Design-Review\.md, DATABASE_SCHEMA.md, THREAT_MODEL.md: References `"Astra"` line numbers (e.g., lines 63, 167–172, 200, 215) and `"Hydrogen's 20 findings"` that do not match `DATABASE_SCHEMA.md` and are absent from the repo and commit `b17190e`.
  - DECISIONS.md vs PROGRESS.md & BACKLOG.md & API_SPEC.md: `DECISIONS.md` marks 6 decisions `Confirmed`, whereas `PROGRESS.md` and `BACKLOG.md` are unmodified and still list `G0-01`/`G0-02` as pending; `API_SPEC.md`, `OPERATIONS.md`, and `UX_FLOWS.md` remain 2-line stubs.
  - PRD.md: Checkout supports `"Apply any eligible coupon"`, yet DATABASE_SCHEMA.md contains no `coupon` or `coupon_redemption` table/uniqueness guard (only `terms:J` and `discount_paise`).
- **Concrete Failure Scenario:** Future contributors cannot audit `"Astra"`/`"Hydrogen"` claims, `G1` implementation begins without a signed-off `API_SPEC.md` (`M1` endpoints/schemas), or launching coupons (`G6`) allows concurrent app + web checkouts to redeem a single-use coupon twice.
- **Recommended Correction & Enforcement:**     &#x20;
  - Update `PROGRESS.md` and `BACKLOG.md` once Haras confirms `PRD v1.1` / `DECISIONS.md`; remove or archive/clarify external `"Astra"`/`"Hydrogen"` line citations so `DATABASE_SCHEMA.md` is self-contained.
  - Fill `API_SPEC.md` for `M1` before coding `M1`, and add a `coupon` + `coupon_redemption (coupon_id, customer_id, order_id)` model with unique per-customer/total usage guards under checkout locks before enabling promotions (`G6`).
- **Verification:** Document consistency check + concurrent dual-channel single-use coupon redemption test at `G6`.
- **Blocking Status:** Updating `API_SPEC.md` for `M1` **blocks `M1` implementation**; coupon model can wait until `G6`; governance cleanup can be done alongside `G0`/`G1` review.

---

## **Open Questions & Assumptions**

### **Confirmed Open Questions for the Owner (Security-Relevant)**

1. **Stack, Runtime, and Android Distribution (`D05`, `D06`, `ADR-0002`):** Which backend/frontend stack is chosen (Django + React/Capacitor vs ASP.NET Core + React Native vs Kotlin vs TWA), and how will the customer Android app (and optional `<= ₹2,000` rider app, noting Google Play registration alone exceeds ₹2,000) be signed, distributed, and force-updated if a vulnerable client version exists?
2. **Identity, Privileged MFA, and Account Recovery (`D05`, `ADR-0004`, `SECURITY.md`):**     &#x20;
   - Which roles require MFA (`Owner` only, or `Owner`, `Manager`, `Support`, `Partner`, `Packer`, `Rider`) and via what factor (TOTP app, WebAuthn/passkey, password+TOTP — not same-phone SMS)?
   - What is the recovery procedure when a customer number is recycled/disputed or a staff MFA device is lost?
3. **Operational Security & Abuse Thresholds (`D03b`, `D08`, `SECURITY.md`):**     &#x20;
   - What are the exact limits for: OTP length, TTL, max wrong attempts, resend cap, per-phone/IP/device/global daily SMS budget; `delivery_code` length, TTL, max attempts, and reissue authority; session lifetimes per role; maximum active unpaid COD orders/amount per customer; and upload size/format rules (or portal-only bill generation)?
   - Will `Support` (`P06`) and `Manager` (`P07`) refund/adjustment approval ceilings be configured before `G5`?
4. **Money, Fee Issuer, Refunds, and Doorstep Cash (`D02`, `D02a`, `D08`, `ADR-0003`):**     &#x20;
   - Who invoices the delivery fee, funds each refund category, and settles multi-seller UPI? Does the selected Indian payment provider support order-locked dynamic doorstep UPI QR/collect with authenticated webhooks + reconciliation APIs?
   - What is the approved cash refund procedure (`PRD.md` line 109), and should doorstep cash collection be strictly forbidden before delivery OTP passes (`F-05`)?
5. **Packer Shortage Calling (`PRD.md` line 80 vs `ARCHITECTURE.md` line 74):** For the pilot, will the manager physically connect the call (no packer-facing software phone/call action), or will a masked telephony provider be approved under `D05`?
6. **Data Retention, Deletion vs Restrictions, and Recovery Targets (`D08a`):** How long are orders, bills, logs, backups, and restriction anchors retained; and what are the approved `RPO`/`RTO` targets?

### **Reviewer Assumptions Separated from Confirmed Findings**

- **Assumed pilot topology:** One shared modular monolith process (`ADR-0001`), one PostgreSQL database, one godown serving multiple progressive Ode zones, two riders (`D01b`), and Indian (`+91`) households in Ode, Anand, Gujarat.
- **Assumed exclusion of unapproved features:** `M1` strictly excludes live OTP, partner orders, UPI, wallet spend, coupons, and customer deletion; findings above distinguish `M1` blockers from `G2`–`G8` / launch blockers accordingly.

---

## **Summary & Next Steps**

### **Top Issues Requiring Correction Now**

1. **Before `M1` coding:** Resolve `F-08` items (1)–(2) and `F-07`/`F-10` M1 gaps: finalize the minimal `M1` contract in `API_SPEC.md`, align `quote` validation (`cart_version`, live price/eligibility/restriction recheck, `slot.ends_at > now()`, IST hours, unexpected-field rejection), scope `command_result` properly with concurrent `23505` handling, and require `M1`-gated input validation, safe errors, lockfile checks, and append-only `audit_event` DB permissions.
2. **Before `G2` (Identity & Staff Scopes):** Resolve `F-01` (privileged non-SMS MFA schema/policy, recycled-SIM protection, restriction-preserving deletion) and `F-03` (`site_service_zone` for single godown, `zone_id` on `product_request`, `offer` price/flag split between `P03`/`P07`, `P04`/`P06` case isolation, `Support`/`Rider` scope rules).
3. **Before `G4`–`G5` & Real-User Launch:** Resolve `F-02` (COD/24h-slot starvation limits), `F-04` (`refund_part` basis for cancel/excess UPI, `order_line` cumulative credit/invoice checks, structural ODE-credit guards), `F-05` (`delivery_code` denial/erasure/lockout/reissue, OTP-before-cash, paid hold protection), and `F-06`/`F-07`/`F-09` (mobile/WebView/deep-link & portal origin isolation, simplified upload/DB-role/encryption design, and `SEC-*` traceability matrix).

### **Product or Architecture Decisions Needed from the Owner**

- Approve stack, DB engine/version, and client distribution/signing model (`D05`, `D06`, `ADR-0001`, `ADR-0002`), plus `M1` API contract (`API_SPEC.md`).
- Decide privileged MFA policy & recovery (`ADR-0004`, `F-01`), pilot rate/COD-cap/OTP/delivery-code limits (`D03b`, `F-02`, `F-05`), and packer shortage-call method (`F-09`).
- Settle `D02`/`D02a`/`D08` financial boundaries (fee issuer, refund funding, seller settlement, mixed-seller UPI provider, approval limits, cash refund procedure, positive replacement fee) before `G5`/live money (`ADR-0003`, `F-04`).
- Set data retention, deletion-vs-restriction policy, and `RPO`/`RTO` targets (`D08a`, `F-01`).

### **Parts Sufficiently Specified for the Next Implementation Step (`M1`)**

Subject to owner approval of the stack/PostgreSQL version (`D05`/`D06`), a small `API_SPEC.md` `M1` section, and fixing the two `M1` contract items in `F-08`:

- **Integer-paise delivery-fee tiers & boundary table** (`PRD.md` §2, `TESTING.md` `AT-03`: `9899 -> 2000`, `9900 -> 1000`, `20000 -> 500`, `25000 -> 0` paise; excluded-only and flexible `0`).
- **M1 synthetic own-stock COD fixture & write set** (`DATABASE_SCHEMA.md` lines 256–266, `PERMISSIONS.md` lines 20–30): deterministic offer-then-lot lock order (`K -> C -> Z -> O -> L`), atomic `lot.held` / `slot.booked` / `cart` consumption, per-line reservation-to-charge equality, and immutable `R1` snapshot (`purchase`, `seller_group`, `order_line`, `revision`, `charge`, `allocation`, `tender`, `command_result`).

### **What I Could and Could Not Verify**

- **Verified directly:** Repository Git status, commit log (`b17190e`), `git diff` across all 12 modified files, and full contents of all 21 repository files (documentation, ADRs, templates, and `.env.example`), including cross-document consistency of business rules, schema columns/constraints, permission boundaries, threat register, and acceptance matrix.
- **Could not verify (does not exist or out of read-only scope):** No application source code, SQL DDL/migrations, API implementation, automated tests, CI pipelines, container/hosting configuration, or dependency lockfiles exist in the repository; no database concurrency/isolation tests, provider sandbox transactions, external legal/RBI compliance reviews, or external `"Astra"`/`"Hydrogen"` review source documents could be verified.