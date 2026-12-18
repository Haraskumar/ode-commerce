# ODE Commerce pilot system design

**Review draft · 7 December 2026 · G1.** No implementation, deployment, provider selection or product-policy approval is implied. Read this alongside the [PRD](PRD.md), [decision register](DECISIONS.md) and [engineering standards](ENGINEERING_STANDARDS.md). The [API](API_SPEC.md), [schema](DATABASE_SCHEMA.md), [permissions](PERMISSIONS.md) and [threat model](THREAT_MODEL.md) are still design stubs. The examples below are review contracts, not existing endpoints.

## Recommendation and authority

**Proposed:** one modular backend, one PostgreSQL database, private invoice storage and a durable job runner from the same release. Serve the website and role-specific staff screens from that backend; the installable customer app uses its API. This lets one developer change, test, release and restore an order and its ledger together. A delayed payment provider must not hold a stock transaction open. Use a durable record of work to bridge that boundary, not a second commerce service.

| Classification | Source and consequence |
|---|---|
| Confirmed | [PRD §§1–7](PRD.md), D01/D03/D04/D04a/D07: two customer surfaces, three languages, phone-verified guests, scoped staff, one checkout and fee, separate sellers/bills, routing, packing cutoff, shortage consent, distinct payment/proof/cash evidence. PRD §8/D10: repeat purchasing is the outcome. These are design constraints. |
| Assumed | D03a: allocate merchandise discounts before fee eligibility. D07a: Android customer app and rider web baseline. Test these interpretations; do not turn them into irreversible data or contract assumptions. |
| Proposed | All technical choices below, including states, API shapes, stack and topology. D01b staffing, D06 monolith and D10a measurement window are not approvals. PRD §9 performance, backup frequency and availability figures are planning targets, not SLAs. D09 concerns tooling, not architecture. |
| Open | D02/D02a, D03b, D05, D08/D08a and D10b; details and blocking points below. The positive fee replacing free delivery is deliberately unset. Reviews and controls in [SECURITY](SECURITY.md) and [TESTING](TESTING.md) specify required evidence, not observed behaviour. |

| Backend option | Pilot trade-off | Recommendation |
|---|---|---|
| Modular monolith | One local transaction can decide stock, order state and money intent; one failure domain and shared database require disciplined module ownership. | Prefer now. A module owns writes to its records; a use case can call several modules inside one transaction. |
| Managed backend with clients writing tables/functions | Less hosting administration, but rules and revocation span client, database policies and functions; privileged money operations still need a trusted service. | Viable hosting option behind the API, not a shortcut around checkout or authorization. |
| Independently deployed stock, order and payment services | Independent scaling and releases, but distributed reservation/compensation, tracing and restore become day-one work. | Defer. Consider extraction only when a measured bottleneck or separate operational owner justifies it. |

Review [ADR-0001: boundaries](adr/0001-pilot-boundaries.md), [ADR-0002: client and runtime stack](adr/0002-client-runtime.md), [ADR-0003: money and recovery](adr/0003-money-boundary.md) and [ADR-0004: identity and sessions](adr/0004-identity-sessions.md). Approving the shape does not authorize purchase, integration or launch.

## System context

```mermaid
flowchart LR
  C["Customer: app or web"] -->|HTTPS| API["ODE backend"]
  S["Partner / packer / rider / manager / support"] -->|scoped HTTPS| API
  API -->|challenge or minimal notification| Msg["OTP and notification services"]
  API -->|order reference and payable amount| Pay["Merchant payment provider"]
  Pay -->|authenticated provider event| API
  API --> DB[("Private transactional data")]
  API --> Docs["Private seller bills"]
```

Clients, including staff browsers, are outside the trust boundary. A logged-in rider is not trusted to state amount paid. Providers are outside ODE: send only fields needed for the operation, authenticate callbacks independently of user sessions and reconcile uncertain outcomes. A shop is a separate seller, not another administrator of the common order.

## Components and ownership

```mermaid
flowchart TD
  UI["Web / portals / mobile API"] --> Scope["Session, scope and field checks"]
  Scope --> Order["Checkout and orders"]
  Scope --> Work["Vendor, packing and task commands"]
  Scope --> Read["Catalogue, history and support views"]
  Order --> Quote["Catalogue, zones, pricing and slots"]
  Order --> Stock["Inventory and reservations"]
  Order --> Money["Tender, seller bills and ledger"]
  Work --> Order
  Work --> Tasks["Custody and assignments"]
  Order --> DB[("One SQL database")]
  Stock --> DB
  Money --> DB
  Tasks --> DB
  Read --> DB
  DB --> Jobs["Leased jobs: notifications, reconciliation, reporting"]
  Jobs --> Ext["Provider adapters and document storage"]
```

Arrows show principal calls, not network services. Identity owns verified principals and grants; pricing owns configuration and quotes; orders coordinates transitions; inventory alone changes sellable quantities. Fulfilment owns seller requests, receipts, holds and rider assignments. Finance owns tender, invoices, credits and reconciliation; support opens a case, not a privileged edit screen. Reporting projects committed records; it never updates order truth.

## Workflow contracts

**Common transaction rule (proposed).** For a mutating command, scope the actor to the resource, lock or compare the current version, enforce transition guards, and commit its effects, audit entry, command result and any outbound work together. Use a client-generated key per intended operation; replay after reauthorization returns the recorded reference/current permitted view, not a stale private response. A reused key with different input is a conflict. Do not call a provider inside the DB transaction. A worker leases a job, uses a stable operation reference, and records the result; after a crash or ambiguous timeout look it up before retrying. If a provider cannot deduplicate or resolve an ambiguous request, park it for reconciliation. Never promise exactly-once network delivery.

| Flow / authority | Persisted facts and atomic boundary | Retry, visible result and recovery |
|---|---|---|
| Guest → verified customer · Identity | Public browse and device language/cart; verify a purpose-bound login challenge. Consume once and resolve/create one principal for the verified normalized number atomically. Bind only the presented guest cart to that session; revalidate it. Orders belong to the verified principal, not a device ID. | Fresh verification on the other channel resolves the same history, wallet and delivery code. Preserve cart on failure/expiry; retry a fresh challenge under limits. Never merge private histories from an unverified phone edit. Escalate disputed or recycled numbers through recovery, not automatic transfer. |
| Quote · Pricing | Store cart version, quantities/sellers, currency, delivery choice/window, capacity estimate, original ETA, discounts and eligibility, rule version, restrictions, expiry and total. Server sums eligible goods across sellers once. Ordinary immediate upper-exclusive boundaries **in paise**: below 9900 → 2000; below 20000 → 1000; below 25000 → 500; otherwise 0. Feasible within-24-hour option → 0 even for excluded-only goods. Nonempty order required. | Changing address, slot, add-on, coupon, stock or stale quote requires server revalidation before order/payment. Show changed terms for acceptance; skip add-on leaves quote unchanged. First compute the ordinary fee. Only if it is zero, the account has lost free delivery and the owner has set a positive replacement, quote that replacement once (immediate or flexible). Leave every positive ordinary fee unchanged; reject activation without an amount. TTL/discount rounding need sign-off; an accepted order uses snapshots, not fresh prices. |
| Submit mixed order · Orders, Inventory, Finance | In one commit validate verified actor, restrictions, coverage, capacity, accepted quote and available stock; create order, seller groups and lines, reserves, one fee and tender intent, then receipt/notification jobs and, optionally, an availability inquiry. Reserve wallet and slot capacity if used. Excluded goods remain payable. | Unique checkout intent consumes accepted quote once. Immediately after commit, return **Order received** with separate payment status (including pending) and partner-delay notice; do not wait for a callback or shop reply; confirm only after required prepayment, stock and partner acceptance. Retry resolves original order. Stale/insufficient stock fails atomically with revised-cart action. |
| Seller billing · Finance | Link issuer-scoped document and immutable line snapshot to seller group; ODE bills own goods only. Store one separate order charge and allocation status. AT-16: 12000 + 5000 + 4000 goods and 500 fee = 21500 paise before tender. Each seller confirms its own bill; separate adjustment references original. | One customer order lists all three seller documents; each seller sees only its own. Retry attaches same document version, not another sale. Missing bill goes to issuing seller for correction. Never issue a guessed fee bill; D02 blocks live settlement, not prototype totals. |
| Direct vs consolidated · Fulfilment | Record accepted source, vendor readiness, packing completion, pickup count and custody. Direct (D01): one eligible shop completes packing; the assigned rider verifies every offer and quantity and collects for doorstep. Multiple shops or ODE plus partner: pickup tasks to godown; mark each receipt once, then godown pack and one final task. Own-only starts at godown. | Deduplicate each handover by task/leg; refuse dispatch with a missing approved line. Show delay on product/cart/checkout and mixed receipt; timing changes update ETA without erasing original. Missing receipt opens an exception; do not fabricate custody. |
| Decline, late partner, shortage · Fulfilment + Orders | Track response deadline. Timeout/decline alerts manager and customer; changed seller/item/price needs agreement. For a shortage after receipt atomically set hold, assign the scoped packer, or route an unassigned direct-order exception to the duty manager to name a packer, persist localized alert and queue enabled push. For the pilot the manager connects the assigned packer to the customer; no shop or packer phone directory. Packer explains the exact revision; record choice, actor, time and agreed revision. | No answer → hold and escalate. Agreement atomically releases unused reserves, secures replacements, applies revised bill and records refund/extra-payment intent. Recheck stock and reopen consent if terms change. ₹260 prepaid less ₹30 goods → ₹230 + ₹5 = ₹235; refund ₹25 once. Obtain express agreement before collecting an increase. No remaining lines → cancel and refund all. |
| Prepaid/doorstep UPI · Finance | Create attempt against bill revision/outstanding amount. Accept final success only from verified backend/provider evidence matching merchant arrangement, currency, amount and reference. In one transaction record receipt and apply it once to tender/allocation; never to rider cash. | Closed app, delayed callback or dropped connection → pending and query provider. No client success flag, screenshot or OTP settles it. If old revision/cancelled order receives late funds, record actual receipt, reconcile excess/refund, never silently reopen or recollect. |
| Delivery, COD and reassignment · Tasks + Finance | Assign/reassign under task version; old rider loses rights immediately. Verify order-bound delivery proof, current rider and required funds. COD records actual collection and rider cash liability; verified UPI creates none. Record delivery once with its proof and payment references. A collection already recorded before proof remains accountable even if handover fails. | Wrong code, missing payment or absent recipient → undelivered exception, timestamp/reason/custody, manager reattempt or return to godown. On offline retry show pending until server confirmation. A stale rider command fails even with its old key. Never display or return the customer’s code in the rider interface; the customer shares it at physical handover. |
| Cash close · Finance | Separate collection, manager acknowledgement of actual receipt, and discrepancy entries by rider/shift/order. Manager receipt, not proof or rider report, reduces held cash. Close reconciles physical cash and provider statements separately from seller amounts due. | Replay handover reference once. Customer sees delivery outcome independently of shift close. Short/extra cash remains a referenced manager discrepancy, not a rewritten collection. |
| Cancellation vs packing · Orders | Same order lock/version for cancellation and packing-complete. Only the assigned godown packer records final completion on own-stock/consolidated routes; only the authorized supplying shop records it on a direct route. Neither a collection rider nor a ready mark on a consolidated partner line closes cancellation; recheck hold and cutoff inside transaction. Cancel winner records terminal state, releases stock/slot/unused tender holds and queues refund for money collected. Packing winner closes ordinary cancellation. | Losing command reads authoritative state. Replays cannot both dispatch and refund for ordinary cancellation. Customer sees cancellation or support route; fulfilment-fault support cases remain possible. |
| Refund and wallet · Finance | Authorized case/revision fixes seller adjustment and tender portions. Lock refundable balances and reserve refund amount, then issue one operation per portion. Track wallet entries separately from external refunds. Aggregator defaults to original method; eligible alternative must belong to payer with recorded express choice. | Partial success resumes only outstanding portion. Pending stays visible; reconcile external reference before reissuing. Change-of-mind ₹110 goods keeps original ₹10 delivery; fault remedies reviewed separately. ODE-only credit cannot pay partner bills without approved arrangement; cash customer needs usable assisted route. Do not enable unspecified cash payouts. |

### Release to prepare, not just a shop reply

An optional prepayment inquiry asks “can you supply these units?” It cannot authorize picking, packing, procurement or pickup. A shop may decline or commit a quantity to a time-limited hold. For godown stock the batch ledger is authoritative. For partner stock the displayed quantity is provisional: the shop must check physical availability and commit units to this request. Track each shop/SKU's confirmed allocatable quantity separately from its catalogue estimate. Serialize acceptance against that balance: if only one unit is confirmed, only one of two requests can claim it. Duplicate accept consumes nothing extra. Without a reliable count, require the shop to set aside and confirm the unit against a single request before accepting; do not manufacture stock from a stale listing. A loser gets the vendor exception/consent flow, never an automatic substitution.

Orders releases preparation only inside a transaction checking the same order/revision is active, all required seller commitments and reservations are live, no shortage hold exists, and any required prepaid amount is verified in full. Record one release per fulfilment/revision and queue notice. The shop portal checks the current release **again** before allowing preparation; a delayed notification is not authority. COD/doorstep UPI do not require prepayment unless the account is prepaid-only (in which case neither method is available).

On expiry, atomically invalidate the unused hold/release, block preparation and notify staff/customer to secure a fresh reservation and reconfirm changed terms or cancel. Cancellation closes outstanding requests. Late partner acceptance or a replayed preparation job sees a closed/stale version: no allocation, no dispatch; return current status and release any obsolete shop hold. Late verified money is still a receipt: reconcile to the original attempt, refund a cancelled order once, or hold an expired order for resolution with the customer; never resurrect the reservation. Re-run the release guards even if a prior worker had a valid lease.

### Custody when fulfilment stops

On a consolidated trip, cancellation **after shop pickup but before godown packing completion** still wins if recorded first. Cancel forward tasks; do not erase the pickup or make the goods available by releasing a database hold. Create a linked return leg for the actual custodian. Manager directs return to shop or godown; the rider keeps custody until the named recipient records handover, quantities and condition. Keep seller ownership throughout. Returned or damaged units enter non-sellable quarantine. An authorized inspector for that stock location records quantity, condition, expiry and disposition; only units explicitly cleared return to the owning seller’s sellable balance. Keep damaged, expired or rejected units segregated for return/write-off. Duplicate return or inspection cannot add stock twice.

If doorstep UPI remains pending, the rider can **end the attempt as payment pending**, notify the customer and hand the exception to the manager without waiting at the door. No parcel handover, second tender or rider cash liability. Record rider, time, package custody and next return/reattempt leg. Preserve the attempt and any OTP verification evidence without logging the code; never consume it as completed handover on a pending attempt. Manager reconciles the provider reference: verified success means no recollection, definitive failure permits a new authorized payment attempt, unknown stays pending. A callback alone never marks delivered. Complete a physical reattempt only with the then-assigned rider, valid customer-provided order OTP (reissue if expired) and required payment evidence.

### Bill revisions: goods, fee and tender are different facts

In the same transaction as an agreed revision, persist (1) net goods by seller and line, (2) the single fee with its issuer/allocation status, and (3) tender allocations by target line or fee, method and original receipt/credit entry. Preserve both revisions. Each target’s tender portions sum to its net price once fully paid; all targets sum to the customer bill. Record any difference as payable or refundable, not an edit to the original receipt. ODE wallet credit is eligible only against ODE's eligible goods/services: **exclude partner goods and the unassigned fee**. An unassigned charge is not ODE revenue.

Illustrative immediate basket, all goods fee-eligible. The ₹30 shortage is a shop line; this example assumes the remaining ODE credit allocation is unchanged. The same goods/fee deltas apply to a UPI-only order.

| Persisted allocation (₹ shown; store paise) | Original accepted bill | Customer-agreed revision | Difference |
|---|---:|---:|---:|
| ODE goods, own line | 100 | 100 | 0 |
| Shop A goods, its lines | 160 | 130 | −30 to Shop A goods |
| Order fee, issuer unassigned | 0 | 5 | +5 to fee, not shop sales |
| ODE credit → ODE line only | 40 | 40 | 0 |
| UPI → ODE goods / shop goods / fee | 60 / 160 / 0 | 60 / 130 / 5 | 220 collected, 195 retained: refund 25 to original UPI |
| Customer bill (goods + fee) | 260 | 235 | −25 |

This shows customer arithmetic, **not** permission to net ₹5 from a shop payout. Open for owner/contract review: fee issuer and destination, refund funder, discount/rounding and split-tender allocation order when an ODE-credit-funded line changes, including whether netting/reallocation is permitted. Preserve original tender restrictions, express choices and any returned credit separately; block unsupported live allocations rather than crediting a different seller or paying twice.

**Split-refund review case, not policy:** Suppose the original goods were ₹30 of eligible ODE goods paid entirely with ODE credit and ₹230 of partner goods paid by UPI. Removing the ODE line means no remaining ODE-credit-eligible target. Restore ₹30 to that wallet; the new ₹5 unassigned fee cannot consume ₹5 of restored ODE credit. With the customer's express agreement, collect ₹5 separately through a supported method, or keep the order on hold for another resolution. Net benefit to the customer is ₹25, but the ledger must show the ₹30 restoration and separate ₹5 due/collection, not a fictitious ₹25 wallet refund. Owner approval of this procedure and a supported fee-collection arrangement are required before using it.

### Product requests and invoice review

**Product request (proposed, PRD §7 customer scope).** A verified customer on either channel submits a short product/pack description in their language. Create a request with owner, zone, text, time and status; replay of the same submission returns the same reference. Customer sees own requests; scoped manager reviews and marks reviewed → fulfilled (link an available SKU) or declined with a customer-visible response. No promise of stock, purchase or order; unrelated customers, riders and vendors cannot read the request.

**Two invoice checks.** Passing file size/type/content scanning and private storage checks makes a file safe to handle, not correct to bill. Before linking it as the customer's matched bill, verify authenticated issuing seller, document number, order and bill revision, own lines, quantities, discounts and amount against the seller snapshot; reconcile all issuer totals plus the single fee without counting it twice. Do not attach the unassigned fee to a seller. Duplicate documents are idempotent; mismatched issuer, amount or revision stays unpublished for seller/manager review. Preserve issued originals and reference them from corrections.

## Data model and allowed transitions

One shared order is a customer resource, not a tenant visible to every participating seller. Model seller and fulfilment location separately: who invoices a line does not change when the godown receives it. Scope stock and staff by location/zone; never encode Ode or the first shop as a global singleton.

| Relationship (proposed logical records) | Invariant and access path |
|---|---|
| Principal → sessions, scoped grants, preferences, addresses, tickets | Unique verified mobile lookup under protected storage; never use a phone number as public ID. Index own orders by customer/time. Ticket grants only relevant fields. |
| SKU → localized variants/aliases, seller offers, batch balances at locations; zone → service windows | Reserve sellable units excluding damaged, expired and reserved stock; choose eligible batches by first expiry. Conditional quantity update or row lock on each balance, deterministic lock order for multiple rows, check nonnegative remainder; uniqueness alone does not prevent oversell. |
| Cart → expiring quote → order → seller groups → lines | Unique consumed quote and unique (order, seller) group. Preserve labels, seller, pack, quantity, price, allocated discounts, coupon, eligibility, fee/slot rule versions, wallet/tender and totals per revision; link revisions, never overwrite originals. Total allocated discounts must equal the original discount in paise. |
| Line → reservations, vendor requests and receipt legs; order → exception and consent | Unique reservation per line/batch/revision and unique receipt per authorized handover leg. Release or consume exactly once. Index pending reservations/jobs by state and due time. Expiry must reconcile paid/accepted orders under lock, not silently remove stock from confirmed orders. |
| Seller group → invoice versions and credit notes; order → one fee per revision | Composite seller/order keys on lines and document associations prevent joining another seller's invoice. Issuer/document number unique within seller and numbering series. Authenticated download resolves issuer and viewer at access time. |
| Order → collection/delivery tasks → assignment history and attempts | One active assignment per task, at most one active final-mile task per order, unique completion per task. Index (assignee, active status); reattempt is a new attempt, not another completed delivery. |
| Bill revision → tender portions → payment attempts, receipts, adjustments/refunds and allocations | Unique provider/account/event for inbox; separate unique provider/account/transaction and business posting key so two distinct success events cannot double-post. Lock tender balance; a genuine second receipt is an unapplied discrepancy to reconcile, not discarded evidence. Refund sum (paid + pending) cannot exceed refundable amount. |
| Principal → wallet postings; rider → cash collections and handovers; seller → settlement entries | Append-only entries with unique economic-effect keys; corrections reverse/link originals. Lock spendable wallet balance for concurrent orders. Settlement reconciles seller net goods + identified fee, discounts/refunds attributed once, against actual tender receipts, payouts and open balances. |
| Command outcomes, outbound jobs, callback inbox, audit | Unique (principal, operation, idempotency key) + request digest; job claim by lease/next attempt. Record minimal payload or references; audit actor/time/reason/resource. Scope reads as carefully as writes. |

**State machines.** Listed arrows are allowed paths, not client-settable status fields. Business holds, payment, custody and settlement are independent. Reject other transitions and log sensitive changes.

| Record | Permitted progression / guard |
|---|---|
| Order | Received → confirmed (stock/acceptances/required prepayment) → packed (completion recorded, no hold) → out for delivery → delivered (proof and required payment). Received/confirmed → cancelled until packing completion. An exception can hold release at any unfulfilled stage; support handles post-cutoff remedies separately. |
| Seller fulfilment / reservation | Requested → accepted (reserved, not authorized to prepare) → released to prepare → ready → collected → received at godown, or direct last mile. Requested → declined/timed out → exception; late responses need current request/version. Held reservation → consumed or released/expired under order guard. |
| Invoice | Awaiting issue → issued by seller → commercially matched and published, or held for correction; issued document remains immutable, corrections are linked adjustments. One failed upload does not replace the issued version. |
| Task | Assigned → acknowledged → collected → handed over. Failed attempt records custody → manager-authorized reattempt or return. Reassignment replaces assignment atomically, preserving custody history; if rider physically holds goods require recorded physical transfer before new rider can deliver. |
| Payment / refund | Intent → pending → verified or definitive failure. Unknown stays pending/review; stale events cannot regress verified funds. Refund authorized → submitted → pending → settled or definitive failure; reconcile before retry with same economic reference. |
| Delivery proof / cash | Unused proof → consumed once at accepted handover, or expired/reissued with old proof invalidated. Cash collected → held by rider → partially/fully acknowledged by manager; compare actual vs expected, preserve discrepancies independently of delivery status. |

**Retention is open (D08a).** Separate deletable profile/contact and task views from records required for invoices, disputes and accounting. Verify identity for deletion requests; remove or pseudonymize fields when permissible, restrict retained records, expire cached documents, audit access and reapply deletions after restore. Agree periods per record, lawful exceptions and backup expiry before launch; do not promise deletion of every invoice on demand.

## API and client boundaries

**Proposed contract:** HTTPS resource reads and explicit command endpoints under `/v1`. Use additive response fields and stable, localized-message-independent error codes; introduce a new version for breaking semantics and support installed clients during migration. Browser forms call the same application commands as the JSON API. Do not expose general-purpose order patching. Lists use scoped queries and cursor pagination; scope checks also apply to exports, notifications and job execution.

| Client / representative groups | Server decision and returned projection |
|---|---|
| Guest and customer: catalogue/search, login challenges, quotes, orders, bills, refunds, wallet, reorder, deletion requests | Public catalogue filtered to area; guest cart is not proof of identity. Verified customer owns order and addresses. Return localized labels, ETA, charge and own documents only. Reorder creates a current cart; history does not reserve yesterday's price. |
| Vendor: own requests, accept/decline/ready/handover, invoice and settlement | Authenticate seller grant, request ownership and current state. Return own SKUs/quantities and prep deadlines; separate billing projection only as needed. No other lines, customer contacts on pickup screens or ODE purchase costs. |
| Godown packer: assigned picks/receipts, shortage proposal/call/consent, complete | Require assignment and location. Show relevant lines, custody and order-scoped contact action for the exception; no address directory or financial report. Backend recomputes revision, not the packer. |
| Rider: active tasks, acknowledge, pickup, failed attempt, proof, cash report | Check current assignment and task phase inside action. Pickup-only projection has origin/items; last mile adds necessary address/landmark/contact/amount. History has outcome and settlement without contact. No delivery-code retrieval or manager acknowledgement. |
| Manager/owner: catalogue, allocation, restrictions, authorized refund, daily close, grants | Enforce business scope, permitted amount/action and MFA; only owner controls privileges. Record effective configuration and reason. External payment status is not editable by staff. |
| Support: scoped tickets, order reference/status, escalation/refund request | Require ticket relationship and separate approval authority; no unrelated search results, direct price changes or independent verification of payments. |

**Representative wire examples** (synthetic, abbreviated; integer INR paise):

| Operation | Request → response |
|---|---|
| `POST /v1/quotes` | `{"cartId":"cart-demo","delivery":"immediate","addressId":"addr-demo"}` → `{"quoteId":"q-demo","cartVersion":2,"goodsPaise":21000,"feePaise":500,"payablePaise":21500,"currency":"INR","partnerDelayPossible":true}`. Full response includes line sellers, eligibility, expiry instant and feasible ETA/window. |
| `POST /v1/orders` with idempotency key | `{"quoteId":"q-demo","cartVersion":2,"method":"cod"}` → `{"orderId":"o-demo","state":"received","payment":"due","billCountIssued":0}`. GET own order after reconnect; documents appear by issuer when issued. |
| `POST /v1/tasks/t-demo/confirm-delivery` with key | Input: expected assignment version and customer-provided delivery code; neither code nor payment credentials echoed. Pending doorstep payment → conflict `{"code":"payment_pending","action":"refresh_status","reference":"r-demo"}`; valid proof alone cannot complete. |
| `POST /v1/orders/o-demo/cancel` with key | `{"expectedVersion":4}` → cancelled and refund status, or conflict `packing_complete` with support action. A timed-out caller retrieves current order before a new intent. |

Invalid input → 400/422; missing/expired session → 401; denied → 403 or non-disclosing 404; state/quote conflict → 409 with permitted refresh action; throttled → 429 with retry guidance. Return correlation reference, never raw provider errors or customer details. A pending operation may return 202 and a scoped status reference. Retry transient errors with bounded backoff and the **same key**; never silently submit a changed quote. Price/fee, stock, restriction, wallet, capacity, actor, seller, assignment and allowed fields are server decisions.

## Security, reliability and deployment

Use [security control/evidence pairs](SECURITY.md) as release requirements. Proposed session design: opaque, revocable server sessions; secure HttpOnly same-site cookies plus CSRF protection on web; secure OS storage for app tokens, expiry and rotation. Alternative: managed identity or short-lived signed tokens; less identity plumbing, but revocation, cost and portability need review. A token never freezes an assignment or refund approval. Require MFA for privileged access, revoke sessions on disable, and separate login from delivery challenge issuance, expiry, attempts and reuse. Rate-limit by identity/device/network with non-enumerating responses. Keep customer-visible delivery code retrievable only via a verified own-order view (protect any recoverable secret); rider gets verification only.

| Trust boundary / failure | Containment and recovery evidence |
|---|---|
| Unauthorized principals or stale client cache | Role + resource + field checks at query and mutation, including document downloads. No offline cache of staff contact data; clear task view on loss of session/reassignment and refresh before action. Previously viewed information cannot be remotely unlearned. Test allowed/denied direct API pairs. |
| Spoofed, replayed or lost provider events | Verify provider-prescribed authentication on original payload, enforce replay controls, match merchant/account, transaction/order, currency and amount. Durably accept inbox before acknowledgement; process idempotently. Periodic status lookup and settlement comparison catch missing callbacks. Unknown or mismatched receipts go to review, not paid. |
| Secrets, uploads and audit | Separate environment credentials, least-privilege services, TLS, encrypted storage and restricted append-only audit. No codes, secrets, payment instruments or unnecessary PII in telemetry/jobs. Validate file type/content/size; quarantine until safe, private non-executable storage for bills, authorize retrieval each time. Revoke leaked keys; inspect sanitized evidence only. |
| Lost connectivity or provider outage | Guest may retain non-sensitive cart and language. Display last known public availability as provisional; signal pending on checkout, collection and proof. Query authoritative status on reconnect. Persist alerts in-app before push; retries cannot clear holds. OTP outage: preserve cart, no unverified checkout. Notify manager of stuck vendor requests, jobs, payments, refunds and cash discrepancies. |
| Recovery and incident response | Page responsible manager/operator with order/reference only. Pause affected payments/dispatch if truth is uncertain, preserve audit and custody, rotate compromised credentials, reconcile with providers before resuming. Drill lost callback, missed notification and restore from backup. Record who decides resumption. |

**Minimum topology (proposed).** TLS ingress → one app process (website, portals, API, callback ingress) and one job process from the same artifact; private relational DB; separate public catalogue assets and private bill storage. The job runner polls indexed due rows for notification, expiry, reconciliation and measurement. Bound batches/retries, lease with expiry and surface overdue/dead jobs to an operator. Single app instance is an availability trade-off; recover before adding replicas. No Kubernetes, broker, live rider GPS or ML dependency.

| Environment | Isolation / purpose |
|---|---|
| Development | Local database, synthetic orders, mock adapters; no production data, accounts or credentials. |
| Test | Disposable isolated database and file namespace per run; real DB transactions for races; deterministic provider doubles for fault injection. |
| Staging | Release-like topology; independent keys, data and private objects, approved provider sandboxes and controlled notification recipients. Validate both customer channels and actual rider login. |
| Production | Separate accounts/keys/DB/storage and restricted operator access; explicit owner authorization. Neither testing nor a successful staging drill enables production. |

**Deploy/restore proposal.** Build one versioned artifact; additive migration first, backfill from recorded facts, validate counts/paise totals, then switch readers. Retain prior compatible artifact; do not roll back a money posting by restoring old application code. Encrypt backups of database and immutable bill versions in an isolated failure domain. Restore to an isolated environment, check documents, assignments, order/stock totals, ledger balances and deletion markers. Suspend external jobs during restore; reconcile provider transactions since the restore point and outstanding cash before resuming. Monitor job lag, pending age, failures, latency, database capacity, backup freshness and restore duration. Choose RPO/RTO with the owner; a scheduled backup is not proof of recovery.

## Technology choices and cost model

**Draft shortlist, no version pinned or provider selected.** Compare A (native Kotlin) and B (React Native) below with candidate C: Django API + PostgreSQL + a shared React/TypeScript customer UI served on the website and packaged with Capacitor for Android. Staff can keep responsive web portals. C trades a second customer UI for WebView, plugin and native-release testing. A browser-hosted TWA is a separate option, not Capacitor. Use the [one-device comparison in ADR-0002](adr/0002-client-runtime.md) before choosing; all candidates share server-side rules and provider boundaries. Validate accessibility, Gujarati/Hindi fonts, app installation/update, weak connections, OTP and payment return flows on supported devices before committing.

| Layer | A: native Android candidate | B: viable alternative | Burden, cost drivers and exit |
|---|---|---|---|
| Customer mobile | Native Kotlin Android; fits an installable Android-first client, no web wrapper ambiguity. | React Native app; portable mobile code if iOS later matters, native integrations still need device testing. | A adds a separate UI and no iOS binary; B adds JS/native upgrade coordination. Budget signing, distribution, builds, QA and upgrades. Keep state/payments behind API so a replacement app can coexist. |
| Website, staff and API | Python/Django, server-rendered responsive pages and JSON commands. Forms, migrations and transactions reduce moving parts; build task-specific screens rather than exposing generic admin to staff. | ASP.NET Core, Razor Pages and JSON endpoints; typed contracts, built-in web hosting, more C# tooling if unfamiliar. | One backend release plus mobile release in either stack. Budget runtime patching, CPU/RAM and two-surface QA. Isolate domain rules; preserve v1 shapes and run acceptance cases against replacement backend. |
| Data | PostgreSQL, shared by both options: row locks, constraints and consistent snapshots support the order invariants. | Same DB for fair comparison; managed or operator-run. | Managed trades fees for less patch/backup work; self-host requires on-call and restore expertise. Budget storage, I/O, backup and recovery. Use portable schema/data exports; retest lock and isolation semantics on migration. An embedded database is simpler locally but not evidence for production races. |
| Identity | Server-managed sessions + approved phone OTP transport; integrates with either backend. | Managed identity with revocation and MFA if verified for both clients. | Own lifecycle and abuse controls vs external availability, SMS/identity charges and lock-in. Use internal stable principals and mapping table; migrate login without re-keying orders. |
| Hosting and objects | Small app runtime plus same-release worker; managed SQL candidate; private object storage by immutable key. | Small VM(s) with supervised processes and own SQL/backup; same private object interface. | Fit: fewer operational components. Managed limits/cost vs VM patching and single-host failures. Estimate compute, storage, requests, egress, backup copies and operator hours. Export SQL and bill objects with checksums; restore elsewhere before switch. |
| OTP, notifications and payments | Independent adapters; persistent localized inbox plus push when enabled. Require verified merchant UPI for prepay and doorstep, merchant onboarding, seller settlement, refund inquiry and sandbox evidence. | Compare vendors on the **same** mixed-order/timeout/partial-refund scenario; internal staff-to-shop portal works without vendor system integration. | OTP sends/retries, messages, transaction/settlement/refund charges and support work drive cost. No verified provider capabilities yet. Keep internal operation IDs alongside provider IDs; drain/reconcile pending attempts on old adapter before switching. |
| Monitoring | Structured redacted logs, service metrics and actionable alerts; start with runtime/host facilities. | Hosted observability if local facilities cannot deliver alerts or retention. | Simple baseline needs an alert recipient and drills; hosted telemetry introduces PII/egress exposure. Budget events, retention, queries and on-call time. Export sanitized records and retain stable metric definitions. |

Official references checked for the shortlist: [Django overview and BSD licence](https://docs.djangoproject.com/en/stable/faq/general/), [transaction API](https://docs.djangoproject.com/en/stable/topics/db/transactions/) and [supported releases](https://www.djangoproject.com/download/); [PostgreSQL locking](https://www.postgresql.org/docs/current/explicit-locking.html) and [licence](https://www.postgresql.org/about/licence/); [Android Kotlin guidance](https://developer.android.com/kotlin/first) and [Kotlin FAQ and Apache 2.0 licence](https://kotlinlang.org/docs/faq.html); [ASP.NET Core overview](https://learn.microsoft.com/en-us/aspnet/core/overview) and [React Native documentation](https://reactnative.dev/docs/getting-started). Before approving dependencies check supported lifetimes, distribution licences (including SDKs), security maintenance and upgrade path for the actual versions. These sources describe tools, not an endorsement or verification of ODE integrations.

Estimate low/base/peak order volumes with the owner: orders × messages/attempts per order; UPI value/count split by method and seller; objects × retained versions/bytes; peak requests × measured service time. Add fixed hosting, restore capacity, engineering/operations time and one-time onboarding/distribution; compare dated quotes including taxes and minimums. No assumed provider price or throughput. Estimate **incremental** one-time and ongoing rider Android costs separately: web baseline while unknown; use web if over ₹2,000. The customer mobile app is not optional under that ceiling.

## Verification, sequence and expansion

Use the [acceptance matrix](TESTING.md) for fixtures and full expected outcomes. Each row below is **planned evidence**; no case has been executed by this design task.

| Component | PRD cases | Evidence for review |
|---|---|---|
| Identity, language, area, pricing, add-ons and restrictions | AT-01–04, AT-12 | Both channels, all languages, close-time boundary, excluded-only/free slot and every paise boundary. Reject altered totals and restricted tenders server-side. |
| Procurement, inventory and consent | AT-05–07 | Direct trip vs consolidated trip; synchronized last-unit transactions, expired/declined vendor response, persistent shortage hold and agreed ₹25 refund; inspect rows and customer view. |
| Finance, tasks and cash | AT-08–09, AT-11, AT-15–16 | Provider sandbox duplicate/delayed receipt and refund, app closes mid-payment, wrong OTP, cash short at shift close, historical seller bills and reconciled ₹215. |
| Packing cutoff and scoped access | AT-10, AT-13 | Race on both routes, inspect winner and all side effects; active rider allowed, former rider denied including queued write, vendor/customer cross-resource denials. |
| Repeat reporting and economics | AT-14, AT-16 | Curated list then Buy again; per-SKU retained purchase dates across app/web, seven-day interval example, exclude retries/cancellations/fully returned goods. One mixed order counts once. Show cohort numerator/denominator or awaiting follow-up; separate all-seller GMV from ODE contribution. |

**Acceptance gaps — proposed additions, not new PRD IDs or test results.** Extend AT-05/06/08 with receipt before payment, two concurrent shop acceptances for one unit, cancellation/expiry before callback, and replay after release: no stale preparation and one receipt/refund. Extend AT-05/10 with cancellation in transit on the consolidated route, return receipt and repeated inspection: no dispatch or double restock. Extend AT-07/11/16 with the three allocation records above and a safe but commercially wrong invoice; expect one ₹25 refund and no published mismatched bill. Extend AT-08/09 with rider exit, delayed success and reattempt: custody accounted for, no second collection, no delivery without fresh handover proof. Extend AT-12 with a restricted but already chargeable basket: ordinary fee unchanged. Add a customer product-request case (PRD §7 has no dedicated AT row): repeat submission, own-status retrieval across channels, manager response and denied cross-customer/zone reads. For direct shortages, test duty-manager assignment and the connected call without exposing contact details (AT-07/13). Use synthetic records and provider sandbox evidence where applicable; none run here.

1. **G0–G1: decide the first slice.** Review ADRs and scope/permissions, synthetic fixtures, schema and API contracts. Compare candidate stack skills/cost and agree rollback objectives before provisioning. Progress on order modelling does not need a fee issuer.
2. **G2–G4: prove the smallest complete order.** Isolated setup after approval → scoped sessions → own catalogue, quotes and reservations → synthetic COD checkout, packing, rider OTP, manager cash handover and shift reconciliation. Exercise failure/retry before broadening.
3. **G5: add partners and electronic money.** Prove custody, seller isolation and shortage/consent first. Gate real money flows on commercial decisions and approved sandbox evidence; reconcile seller adjustments, refunds and separate fee.
4. **G6–G7: finish launch surfaces and rehearse.** Installable app and website, three languages, staff logins, restrictions, notifications, recommendations and measurement. Show recovery on actual rider device, restore and rollback, alert response, low-network scenarios and manual financial close. Review security evidence, costs and remaining legal/operating choices. PRD §9 p95 ≤500 ms for common reads at 100 concurrent pilot sessions, daily backups and 99.9% monthly availability are planning targets, not verified results.
5. **G8: one household then verified areas.** Owner authorizes live pilot separately. Review ETA, shortages, cash, pending refunds and operational capacity before each expansion. Whole-Ode coverage within 2–3 days **from first household** is an operating target, not build duration. Extend zone/location grants and scoped fixtures before a second godown or town. If measured job lag grows, run more workers; if reporting loads hurt checkout, move projections off the write path. Consider a separate service only with an explicit owner, measured need, consistency design and new ADR.

## Decisions requiring owner approval

Approve/revise ADR-0001 (deployment and transaction boundary), ADR-0002 (stack, customer distribution and hosting direction), ADR-0003 (financial boundary, provider/settlement contract) and ADR-0004 (session, recovery and access design). Approve runtime dependencies, paid providers and launch separately. No ADR changes an existing D-series decision.

## Questions that block implementation

- **Foundation:** which stack, supported devices/distribution and session/MFA/recovery option? Blocks scaffold, identity integration and final client contracts, not workflow design.
- **Final pricing/routing:** confirm sellable-unit interpretation, discount allocation/rounding, quote lifetime, capacity/reservation expiry and response deadlines. Blocks production quote/routing rules, not synthetic boundary tests.
- **Live money:** who issues the fee, funds each refund and receives each tender; which provider supports the contract and verifiable doorstep UPI; what are partner terms, approval limits, return windows and assisted cash refund path? Blocks real settlement, issuance and affected remedies, not the own-stock COD rehearsal.

## Questions that do not block early implementation

Actual excluded SKUs, curated items, restricted-account fee/incident policy, first household, active zones, closed-hours booking, staffing and rider-app estimate can follow the first slice; do not enable affected behaviour without configuration. Confirm privacy/legal duties, retention, upload/session limits, recovery objectives, incident contacts and budget before operational sign-off. Confirm the repeat window and decide a success threshold after cohort observation. Cross-seller credit stays unavailable without an appropriate approved arrangement.

## PRD requirement IDs covered

CUS-01, CUS-02, CUS-03, CUS-04, CUS-05; ADM-01, ADM-02, ADM-03, ADM-04, ADM-05, ADM-06; VEN-01, VEN-02; PKG-01, PKG-02; RID-01, RID-02; SUP-01; PAY-01, PAY-02; SEC-01. See [PRD §9](PRD.md#9-acceptance-cases-and-release-evidence) for the authoritative case-to-requirement mapping.

## Checks actually performed

Reviewed repository instructions, product/decision baseline, pending designs, test matrix, roadmap and ADR template. Walked the mixed-seller, prepaid-shortage, cancellation and rider-reassignment paths against the PRD; consulted the official shortlist references above. These are document reviews, not implementation evidence.

## Anything not verified

No stack build, device installation, diagram rendering, concurrency test, sandbox transaction, identity delivery, restore, security audit, vendor contract, cost quote, legal advice or performance result. All deployment and rollout gates remain future work.

## Owner review in four decisions

| Decision | Scope / exit |
|---|---|
| Approve now | Backend and worker boundaries, receipt vs preparation, custody, revision records and review guards; no stack purchase or policy default implied. |
| Prototype before choosing | Compare shared React/TypeScript + Capacitor against browser and native requirements on one actual target Android device (ADR-0002). |
| Blocks live payments/settlement, not synthetic COD | Approve fee issuer, allocations, funding, permitted refund routes and provider evidence before collecting or paying real money. |
| First independent AI feature after foundation/task approval | Own-stock COD checkout from a verified synthetic cart: quote in paise, atomically reserve the last unit, create one received order with cash due and no cash posting. Retry returns the same order; a competing cart cannot reserve it. No partner, UPI or fee-issuer integration required. |
