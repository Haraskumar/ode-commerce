# Pilot database design: from checkout to cash handover

**Status:** the broader pilot schema remains proposed. D05a approves PostgreSQL 17 for the synthetic M1 migration only. Use the [PRD](PRD.md) and [decision register](DECISIONS.md) for business authority.

**Repository check.** The architecture now separates order receipt from preparation authority, provisional partner stock from accepted claims, physical return from sellable inventory, and customer refunds from seller and fee adjustments. It specifies manager-connected shortage calls, a rider exit for pending doorstep UPI, scoped product requests and separate commercial/upload checks for invoices. The shared web/Android stack is still a [shortlist](adr/0002-client-runtime.md). The [API](API_SPEC.md) and [permission matrix](PERMISSIONS.md) remain stubs: exact endpoint projections, approval limits and recovery procedures still need design. The architecture names a refund ceiling and durable effects but does not give their database guard keys; this draft proposes them. The [money ADR](adr/0003-money-boundary.md) does not establish a fee issuer, provider capability or funding agreement.

**Review basis:** [independent review, including Hydrogen findings 1–20](ODE-Database-Design-Review.md). Its failure scenarios inform proposed acceptance checks, not policy approvals or evidence from a running database.

## ER views

Each edge label names the child's FK to the parent's UUID primary key `id`. Views show principal paths; secondary references and write constraints are in the dictionary. A circle at the parent end means optional parent. A draft basket can be empty; a committed purchase cannot.

### 1. Identity, staff and seller scope

```mermaid
erDiagram
    principal ||--o| customer : principal_id
    principal ||--o{ session_record : principal_id
    principal ||--o{ staff_grant : principal_id
    seller o|--o{ staff_grant : seller_id
    site o|--o{ staff_grant : site_id
    zone o|--o{ staff_grant : zone_id
    zone ||--o{ site : zone_id
    seller ||--o{ site : operator_id
    customer ||--o{ account_rule : customer_id
```

### 2. Catalogue, godown stock and reservations

```mermaid
erDiagram
    product ||--o{ sku : product_id
    sku ||--o{ offer : sku_id
    seller ||--o{ offer : seller_id
    site ||--o{ lot : site_id
    offer ||--o{ lot : offer_id
    lot ||--o{ reservation : lot_id
    order_line ||--o{ reservation : line_id
    lot ||--o{ stock_entry : lot_id
```

### 3. Order, revisions and invoices

```mermaid
erDiagram
    cart ||--o{ quote : cart_id
    quote ||--o| purchase : quote_id
    customer ||--o{ purchase : customer_id
    purchase ||--|{ seller_group : order_id
    seller ||--o{ seller_group : seller_id
    seller_group ||--|{ order_line : group_id
    offer ||--o{ order_line : offer_id
    purchase ||--|{ revision : order_id
    revision ||--|{ charge : revision_id
    order_line o|--o{ charge : line_id
    revision ||--o{ invoice : revision_id
    seller ||--o{ invoice : issuer_id
```

### 4. Fulfilment, delivery and custody

```mermaid
erDiagram
    order_line ||--o{ partner_request : line_id
    revision ||--o| packing : revision_id
    purchase o|--o{ service_case : order_id
    service_case ||--o{ remedy_line : case_id
    charge ||--o{ remedy_line : original_charge_id
    purchase ||--o{ task : order_id
    task ||--o{ assignment : task_id
    principal ||--o{ assignment : rider_id
    assignment ||--o{ attempt : assignment_id
    task ||--o{ custody : task_id
    order_line ||--o{ custody : line_id
    purchase ||--o{ delivery_code : order_id
```

### 5. Tender, refunds and cash settlement

```mermaid
erDiagram
    purchase ||--o{ tender : order_id
    charge ||--o{ allocation : charge_id
    tender ||--o{ allocation : tender_id
    tender ||--o{ receipt : tender_id
    service_case ||--o{ refund_part : case_id
    receipt ||--o{ refund_part : receipt_id
    customer ||--o{ wallet_entry : customer_id
    receipt ||--o{ cash_match : receipt_id
    cash_handover ||--o{ cash_match : handover_id
    seller ||--o{ seller_posting : seller_id
```

## Proposed relational dictionary

**Notation applies to every row.** Every table has `id` (UUID, non-null PK) and `created_at` (non-null UTC instant). All additional fields are required unless marked **?**. `field>parent` means UUID FK to parent.id; `field?>parent` means nullable FK. S = bounded text, N = integer count/version, M = bigint INR paise, T = instant, D = date, B = boolean, X = encrypted bytes, H = protected digest, J = validated versioned structured value. Money/counts nonnegative except explicit signed deltas. Dates/windows use India local time for business decisions. Enumerated states/kinds use constrained values, not arbitrary user text. **U** = unique key, **I** = lookup index. PK/U already indexed. Index FK join paths where not covered; indexes after I identify additional access patterns.

**Shared lifecycle:** no cascading deletes across any of these FKs. Retain financial/custody history, retire masters, append linked corrections; do not hard-delete principals or sellers underneath old orders. Short-lived credentials, carts, jobs and private fields may be expired, erased or pseudonymized only under reviewed retention rules and after checking references. The module shown owns writes on behalf of the listed actor. A shared database is not permission for every module or staff account to read all columns.

### Identity, operations and catalogue

| Relation · module / writer | Additional fields | Keys, checks, lookup and lifecycle |
|---|---|---|
| principal · Identity / verified onboarding | phone_lookup:H?, phone_cipher:X?, state:S | U verified non-null lookup; set both phone fields together on verification. Disable and revoke, never reuse ID. Staff identity need not have a customer profile. |
| customer · Identity / verified customer | principal_id>principal, language:S | U principal_id; en/gu/hi. Both clients resolve same profile. |
| session_record · Identity / authentication service | principal_id>principal, digest:H, expires_at:T, revoked_at:T?, assurance:S | U digest; I principal_id for revocation. Expire or revoke; no bearer secret stored as plaintext. |
| login_challenge · Identity / authentication service | phone_lookup:H, verifier:H, expires_at:T, attempts:N, consumed_at:T? | I(phone_lookup,created_at) for rate control. Commit attempts; expire or consume once. Separate from delivery codes. |
| zone · Operations / manager | code:S, active:B, coverage:J | U code; disable area, preserve historical orders. |
| seller · Registry / owner or scoped manager | code:S, kind:S, legal_label:S, active:B | U code; ODE or partner. Archive rather than rewrite issued documents. |
| site · Operations / manager | operator_id>seller, zone_id>zone, code:S, kind:S | U code; I(zone_id,kind) for shop/godown. Site operator need not own goods physically there. |
| staff_grant · Identity / owner | principal_id>principal, role:S, seller_id?>seller, site_id?>site, zone_id?>zone, ended_at:T? | I(principal_id,ended_at); active identical scoped grant unique including null dimensions. Vendor requires seller, packer site, area manager zone. Absent scope is not a wildcard. End row on revocation. |
| account_rule · Policy / authorized manager | customer_id>customer, kind:S, actor_id>principal, reason:S, starts_at:T, ends_at:T? | I(customer_id,kind,starts_at); lock customer before recording/lifting restriction; no overlapping periods for same kind. Audit reason and review. |
| slot · Operations / manager and checkout | zone_id>zone, starts_at:T, ends_at:T, capacity:N, booked:N, closed:B | U(zone_id,starts_at,ends_at); start < end; booked ≤ capacity. Proposed one capacity pool per zone; check overlapping buckets under zone lock. |
| policy · Pricing / authorized manager | version:S, rules:J, replacement_paise:M? | U version; immutable fee tiers, algorithm/rounding identifiers, effective terms. Replacement absent or positive. |
| product · Catalogue / manager | code:S, names:J, aliases:J | U code; localized catalogue/search source, not a seller or price. |
| sku · Catalogue / manager | product_id>product, code:S, variant:S, pack:S | U code; U(product_id,variant,pack); one saleable unit incl. a catalogue multipack. |
| offer · Catalogue / manager and own shop | sku_id>sku, seller_id>seller, unit_paise:M, mrp_paise:M, fee_eligible:B, credit_eligible:B, listed:B, indicative_qty:N? | U(seller_id,sku_id); I(sku_id,listed). Manager sets policy flags; partner updates own availability. Quantity shown by shop is provisional. Unlist rather than delete. |
| lot · Inventory / receiver or confirming shop | site_id>site, offer_id>offer, lot_code:S, expiry:D?, cleared:N, held:N, quarantine:N | U(site_id,offer_id,lot_code); I(offer_id,site_id,expiry) for first-expiry picking. held ≤ cleared. Sellable = cleared − held only if unexpired; quarantine separate. Explicit bucket for unbatched units. |
| stock_entry · Inventory / receiver, packer, inspector | lot_id>lot, line_id?>order_line, actor_id?>principal, reason:S, cleared_delta:N, quarantine_delta:N, effect_key:S | U effect_key; I(lot_id,created_at) for reconciliation. Append signed physical movements and update lot together. Receipt, issue, inspection, reversal; holds are not physical movements. |
| reservation · Inventory / checkout or shop acceptance | line_id>order_line, lot_id>lot, offer_id>offer, generation:N, qty:N, state:S, bin_ref:S?, expires_at:T? | U(line_id,lot_id,generation); I(state,expires_at). Positive qty, same offer. Held → released/expired if untouched, or picked → consumed at pack completion for own stock (shop claims consumed on verified pickup). Picked cancellation/expiry → awaiting inspection (still held) → released to shelf or moved to quarantine once. Keep earlier claims on replacement. |

### Checkout, bill and support

| Relation · module / writer | Additional fields | Keys, checks, lookup and lifecycle |
|---|---|---|
| cart · Checkout / guest or customer | guest_digest:H?, customer_id?>customer, version:N, language:S, state:S | U non-null guest_digest; I(customer_id,state). Guest token or verified owner, not both. Bind under lock; open → consumed/abandoned. |
| cart_item · Checkout / cart owner | cart_id>cart, offer_id>offer, qty:N | U(cart_id,offer_id); positive qty. Mutable intent, never historical invoice data. |
| quote · Pricing / server | cart_id>cart, customer_id>customer, slot_id>slot, policy_id>policy, cart_version:N, terms:J, address_cipher:X, expires_at:T | I(cart_id,created_at); immutable terms = quantities, source, labels, unit prices, discount shares, eligible subtotal, fee, mode/window, ETA and tender proposal. Supersede when stale. |
| purchase · Orders / checkout and transition handlers | quote_id>quote, customer_id>customer, slot_id>slot, reference:S, state:S, version:N, route:S, mode:S, effective_revision_id?>revision, address_cipher:X, original_eta:T, latest_eta:T, delivered_at:T? | U reference; U quote_id; I(customer_id,created_at), I(slot_id,state). Received → confirmed → packed → dispatched → delivered; cancellation allowed until packing completion. Original ETA immutable. |
| seller_group · Orders / checkout or agreed re-source | order_id>purchase, seller_id>seller, issuer_label:S | U(order_id,seller_id); I(seller_id,order_id). Retain even after a line is removed. |
| order_line · Orders / checkout or agreed revision | group_id>seller_group, offer_id>offer, seller_id>seller, line_no:N, product_label:S, pack_label:S | U(group_id,line_no). Offer must belong to group seller. Stable line and catalogue link; substitute/new seller gets a new line. |
| revision · Orders / checkout or adjustment handler | order_id>purchase, seq:N, policy_id>policy, previous_id?>revision, reason:S, route_snapshot:S, display_language:S, state:S, agreed_at:T?, total_paise:M | U(order_id,seq); I(order_id,state,seq). Initial agreed; proposed → agreed/rejected. Immutable amounts. Compare-and-set purchase.effective_revision_id from previous_id to this revision under purchase lock. Initial pointer may be null only inside the creation transaction; require non-null, agreed and same purchase at commit. Old agreed revisions stay immutable; read obligations only via the pointer, never MAX(seq) or sums over history. |
| charge · Pricing / bill calculation | revision_id>revision, order_id>purchase, line_id?>order_line, kind:S, qty:N, unit_paise:M, discount_paise:M, net_paise:M, fee_eligible:B, credit_ok:B, fee_issuer_id?>seller | Goods U(revision_id,line_id), net=qty×unit−discount. Fee: no line, qty=1, one per revision even when zero, nullable issuer. Goods never have fee issuer. Removed line may have zero qty. I line_id for price history. |
| invoice · Billing / issuing seller and matcher | revision_id>revision, issuer_id>seller, series:S, number:S, kind:S, original_id?>invoice, object_key:S, digest:H, amount_paise:M, scan_state:S, match_state:S | U(issuer_id,series,number); U object_key; I(revision_id,issuer_id). Private immutable object; document/credit note references original for corrections. Unmatched → published only after safety AND commercial checks. |
| invoice_item · Billing / issuing seller and matcher | invoice_id>invoice, charge_id>charge, amount_paise:M | U(invoice_id,charge_id); same revision and seller; credit note matches original/revised difference. Validate all lines and document sum. Prevent duplicate publication for same seller goods on same revision. |
| service_case · Support / customer, scoped staff and approver | customer_id>customer, order_id?>purchase, revision_id?>revision, owner_id?>principal, kind:S, state:S, detail_cipher:X, decided_by?>principal, decided_at:T?, decision:S?, refund_limit:M? | I(owner_id,state), I(order_id,kind,state). Open shortage = hold; record exact revision, call outcome/time/actor. Approved remedy fixes refundable ceiling; one authority per adjustment, never two cases for same remedy. Product request can lack order: own submission → review → response, not an order. |
| remedy_line · Support and Finance / scoped approver | case_id>service_case, original_charge_id>charge, affected_qty:N, retained_qty_delta:N, remedy_paise:M, funding_seller_id?>seller, disposition:S | U(case_id,original_charge_id); I original_charge_id for cumulative remedies. Signed retained-quantity change only for actually returned delivered goods; a shortage before delivery is not a retained purchase. Approve under the order lock; forbid duplicated quantity/overlapping remedies across cases. Keep goods/fee attribution distinct, funding unset until decided. Gross removed value need not equal net customer refund: authorize the case ceiling against agreed revised charges and collected tender. |
| notice · Orders / domain handler | order_id>purchase, revision_id?>revision, language:S, code:S, effect_key:S, read_at:T? | U effect_key; I(order_id,created_at). Persist localized receipt, delay, shortage or outcome; optional push via job, not consent. |

### Fulfilment and custody

| Relation · module / writer | Additional fields | Keys, checks, lookup and lifecycle |
|---|---|---|
| partner_request · Fulfilment / Orders and owning shop | line_id>order_line, revision_id>revision, generation:N, qty:N, state:S, respond_by:T, prep_eta:T?, released_at:T? | U(line_id,generation); I(state,respond_by). Positive qty. Inquiry → accepted with claim or declined/timed out. Released to prepare → ready → collected only under current order guards. |
| packing · Fulfilment / manager assigns, scoped packer or direct shop completes | revision_id>revision, site_id>site, assignee_id?>principal, state:S, checklist:J, completed_at:T?, completed_by?>principal | U revision_id; I(site_id,state). Assigned → in progress → complete or superseded. Completion requires actor/time, approved quantities and custody. |
| task · Dispatch / scoped manager | order_id>purchase, kind:S, from_site_id>site, to_site_id?>site, parent_id?>task, state:S, version:N | I(order_id,kind,state); unique active final-mile leg/order. Collection to godown, last mile to customer or return to named site. On failure preserve custody; return task may start in rider custody (from_site identifies last recorded origin). |
| assignment · Dispatch / scoped manager | task_id>task, rider_id>principal, starts_at:T, ends_at:T? | Unique active row/task; I(rider_id,ends_at). End and append, no overlapping assignment periods. Do not change past rider. |
| custody · Fulfilment / authorized handing and receiving actors | task_id>task, line_id>order_line, qty:N, kind:S, from_actor_id?>principal, to_actor_id?>principal, receiving_site_id?>site, effect_key:S | U effect_key; I(line_id,created_at). Append verified pickup/receipt/transfer/delivery/return. Positive qty, authorized holder and receiving party/site per leg. Never infer goods moved from assignment alone. |
| delivery_code · Delivery / trusted service | order_id>purchase, generation:N, verifier:H, protected_code:X?, expires_at:T, attempts:N, state:S | U(order_id,generation); one active generation/order. Verified customer only may retrieve recoverable code. Bound attempts, expire or consume at valid handover; erase ciphertext afterward. |
| attempt · Delivery / currently assigned rider | assignment_id>assignment, code_id?>delivery_code, effect_key:S, result:S, reason:S?, proof_checked_at:T?, custody_status:S | U effect_key; I(assignment_id,created_at). Append failed/pending/success. No raw code. Successful completion also requires accepted payment evidence. |

### Finance and reliable operations

| Relation · module / writer | Additional fields | Keys, checks, lookup and lifecycle |
|---|---|---|
| tender · Finance / checkout or authorized payment | order_id>purchase, method:S, intent_key:S, expected_paise:M, state:S, provider_account:S?, provider_ref:S? | U intent_key; U non-null(provider_account,provider_ref); I(order_id,state). Positive COD, UPI or wallet portion; created → pending → resolved/failed; for wallet add hold expiry and held/captured/released state before use. Same intended operation, same reference. |
| allocation · Finance / accepted bill revision | charge_id>charge, tender_id>tender, amount_paise:M | U(charge_id,tender_id); I tender_id. Positive application to one charge; due COD is allocated but not received. Immutable per revision; allocation is not a receipt. |
| receipt · Finance / verified provider, wallet handler or assigned cash collector | tender_id>tender, source_namespace:S, source_ref:S, received_paise:M, applied_paise:M, rider_id?>principal, received_at:T, shift_ref:S? | U(source_namespace,source_ref); I(tender_id,received_at), I(rider_id,shift_ref). Positive gross; applied ≤ gross. Unexpected excess remains unapplied for review. Cash requires rider/shift; electronic payment never creates rider liability. |
| refund_part · Finance / approver and reconciliation worker | case_id>service_case, revision_id>revision, receipt_id>receipt, effect_key:S, amount_paise:M, destination:S, instruction_ref:S?, external_ref:S?, state:S | U effect_key; I(receipt_id,state), I(case_id,state). Positive amount; reserve against case and receipt; authorized → pending → settled or definitive failure. Eligible alternate needs payer instruction. |
| wallet_entry · Finance / scoped credit or debit handler | customer_id>customer, receipt_id?>receipt, refund_id?>refund_part, delta_paise:M, effect_key:S, reason:S | U effect_key; U non-null receipt_id for spend, U non-null refund_id for restoration; I(customer_id,created_at). Nonzero signed entries; not both references. Append reversal, never edit balance. For split tender, reserve under customer lock, post debit only at capture; released holds never become debits. |
| cash_handover · Cash close / receiving manager | rider_id>principal, manager_id>principal, shift_ref:S, actual_paise:M, reference:S, original_id?>cash_handover, kind:S | U reference; I(rider_id,shift_ref). Immutable actual acknowledgement, distinct from collection. Correction references original; signed effect determined by receipt/reversal kind. |
| cash_match · Cash close / manager | handover_id>cash_handover, receipt_id>receipt, amount_paise:M | U(handover_id,receipt_id); I receipt_id. Positive allocation of actual handover to same rider's cash collections, partial allowed; unmatched overage reported. |
| seller_posting · Finance / approved accounting handler | seller_id>seller, revision_id>revision, charge_id?>charge, refund_id?>refund_part, kind:S, delta_paise:M, effect_key:S, external_ref:S? | U effect_key; I(seller_id,created_at). Append sale, funded refund, contractual deduction, payout or reversal; signed amount. Unassigned fee remains on bill, not a seller posting. No live funding inferred. |
| command_result · Command handler / authenticated actor | actor_id>principal, operation:S, client_key:S, input_digest:H, order_id?>purchase, result_ref:S | U(actor_id,operation,client_key); write result reference with mutation. Changed input conflicts. Reauthorize replay; no cached private response. |
| job · Originating module and worker | order_id?>purchase, revision_id?>revision, kind:S, effect_key:S, next_at:T, lease_until:T?, claim_generation:N, state:S, attempts:N, operation_ref:S | U effect_key; I(state,next_at), I lease_until. Queued → leased → done/retry/review. Reference to work, never permission to act. |
| provider_event · Finance / verified ingress and worker | provider_account:S, event_ref:S, transaction_ref:S, payload_digest:H, verified_evidence_ref:S, kind:S, state:S | U(provider_account,event_ref); I(provider_account,transaction_ref), I state. Durable inbox after authentication; process/park with minimal evidence. |
| audit_event · Domain handlers / restricted writer | actor_id?>principal, order_id?>purchase, operation:S, resource_ref:S, reason:S, correlation:S | I(order_id,created_at), I correlation. Append actor/time/reason/reference; null actor only for identifiable system process. No credentials or private payloads. |

## Integrity across modules

- **Scope consistency:** each line offer's seller must equal its group's seller; lot offer must match reserved line. A charge's line, its revision, assigned tender, invoice, refund case/receipt and associated posting must trace to the same purchase where applicable. Goods invoice issuer = group seller; fee invoice issuer = assigned fee issuer, never null. Invoice item belongs to document revision. Refund owner = original payer; wallet owner = order customer. Case revision and predecessor revision belong to their order. Task, attempt's code and custody line must match task order. Cash matches must reference actual cash from the acknowledging manager's named rider. No reassignment of identifying parent FKs.
- **How to enforce:** on paths where scope IDs are carried down, declare composite UNIQUE parent keys and matching composite FKs, not independent FKs to arbitrary valid IDs. Otherwise use a guarded module write/constraint trigger resolving the immutable FK path. Restrict bypass writes, including imports. Validate cross-row sums while holding parent locks; ordinary column CHECKs cannot enforce them. Least privilege still needs API checks on every read.
- **Cardinality and sums:** submitted purchase has at least one seller group/line and one initial agreed revision. On acceptance require one fee charge (even if zero), at most one goods charge per line, revision total = sum(net charges), and sum(tender allocations per charge) = amount owed including amounts still due. Zero targets need no allocation. No credit allocation to partner goods or an unassigned fee. Freeze agreed quantities, seller, eligibility, tender targets and policy; corrections append revisions, not destructive updates.
- **PostgreSQL-specific illustrations, not DDL:** partial unique indexes on assignment(task_id) for open assignments and charge(revision_id) for fee rows prevent *two*, not *zero*. Validate existence of fee when committing agreement. Serialize assignment history under task lock, with end > start. If backdated non-overlap is later required, consider range exclusion per task; no extension assumed for the pilot.
- **Quote:** server computes one fee from eligible net merchandise across sellers. Immediate upper-exclusive thresholds in paise: below 9900 → 2000, below 20000 → 1000, below 25000 → 500, otherwise 0. Nonempty excluded-only basket has zero eligible amount but positive goods. Feasible flexible delivery within 24 hours → 0. Reject empty cart, inactive zone or impossible window; respect 06:00–22:00 India time. First compute ordinary fee; replace **only an otherwise-free fee** for an active restriction after the owner configures a positive amount. Keep positive ordinary fees unchanged. No COD/doorstep UPI for prepaid-only accounts; suspension does not remove support/history. Wallet is tender, not a discount. Discount allocation/rounding and actual excluded SKUs are not decided by this schema.

## Functional dependencies and deliberate snapshots

| Candidate key / determinant | Facts it determines |
|---|---|
| principal.id; verified phone_lookup while present | Current principal identity. Phone can change/recycle: customer orders reference stable customer.id, not a phone. customer.id and customer.principal_id each determine profile/language. |
| product.id or product.code; sku.id, sku.code or (product_id,variant,pack) | Product determines current names; SKU determines product and saleable pack/variant. SKU does not determine seller's price. |
| offer.id or (seller_id,sku_id) | Current sell price, eligibility and listing for that seller. Expand to location-specific offers/effective periods if needed. |
| lot.id or (site_id,offer_id,lot_code) | Expiry and quantities for exactly one owner/offer at one site. Site alone cannot determine ownership. |
| purchase.id, reference or quote_id | Customer, order-time slot, route and status. Not a seller, payment receipt or cash settlement. |
| seller_group.id or (order_id,seller_id); order_line.id or (group_id,line_no) | Group determines seller and order; line determines source offer and captured label. Quantity and payable are revision facts, not current offer attributes. |
| revision.id or (order_id,seq); invoice.id or (issuer_id,series,number) | Revision determines agreed terms for an order. Issuer-scoped document key determines bill revision, private file and amount; document number alone is not unique. |
| (charge_id,tender_id); (source_namespace,source_ref) | Allocation amount on a specific revision; independently, identity of an actual receipt regardless of callback count. |

Mutable masters and links target **third normal form**: each non-key attribute describes the whole key, not another non-key attribute. Keep products apart from prices, roles apart from customers, and invoice ownership apart from packing location. Treat localized labels and versioned policy/quote structures as value objects; normalize translations/aliases if independent editing or querying warrants it. Historical records intentionally repeat facts: accepted terms/labels come from the quote, charges are authoritative for revised arithmetic, total is a checked sum. Retain catalogue links without using today's prices on yesterday's bill. Lot counts and slot booked count are transactional caches, reconciled to stock entries/active reservations and active bookings. Wallet balance, rider difference and seller payable derive from postings, not editable totals. No claim that immutable snapshots are themselves fully normalized.

## Transactions, isolation and recovery

**Proposed isolation:** short read-committed transactions with locked parent rows, conditional quantity updates, expected versions and unique keys. Lock the aggregate parent **before** querying child totals or checking absence of a row. For a predicate without a stable guard, add a guard row or use serializable isolation and retry. Define one lock order for all writers: claim command key, then customer/cart, order, zone/slot, affected offers sorted by ID, then their candidate lots sorted by ID, task/assignment, and finance parents (case, tender, receipt, handover; sorted IDs within class). Recheck rows discovered before locking. Deadlock/serialization failure → roll back the **whole** command and retry with bounded backoff and same key; exhausted retries are explicit failures. Unknown commit outcome → resolve original key before any new attempt. No phone call, push or provider operation inside a DB transaction.

| Command | Atomic checks and writes | Failure and retry |
|---|---|---|
| Guest verification / checkout | Verification consumes login challenge, resolves unique verified identity and binds only the presented cart. For checkout claim key, lock customer/cart, validate quote/expiry, permitted tender, area/slot, unchanged cart and sellable quantities. Serialize stock writers (including correction/release/expiry) on every affected offer in ascending ID order before candidate discovery. Lock its lots by ID, then allocate by earliest expiry, undated last, ID tie-break. Proposed fixture convention: expiry date is inclusive through that date in Asia/Kolkata; confirm operational interpretation before using real batches. Recompute availability after guards; skip depleted lots. Insert purchase, groups/lines, agreed revision/charges, reservations, tender/allocations and result (queue notices/jobs with the feature that needs them); book slot and consume cart. | Two buyers of one unit → one reservation, loser gets revised-cart action. Any shortage rolls back **every** SKU and slot. Duplicate key returns same authorized reference; distinct keys cannot consume same quote twice. Post-commit show **received**, payment separately and possible partner delay; not automatically confirmed. |
| Shop acceptance / release | Displayed offer is provisional. A separate stock-entry command records verified physical availability once. Under order, offer and shared lot locks, acceptance can only claim that pre-recorded quantity; it cannot replenish the pool. When no maintained count, require physical set-aside recorded once in a common shop/SKU bucket, not one newly invented unit per request. Release per request/revision once only when all commitments live, no hold, order current and full required prepayment verified. COD need not prepay. | For two requests on last shop unit only one can claim stock. Decline/timeout informs staff/customer. Late acceptance after cancellation/expiry is stale. Preparation job rereads guards; inquiry or old notification cannot authorize work. |
| Expiry / shortage | Expire only unused holds under same order/lot locks, invalidate preparation authority and escalate paid/committed orders for resolution. Post-receipt shortage writes open case, persistent alert and pack hold together. Duty manager assigns an unassigned direct exception and connects packer to customer. Show full proposal; record actor/time/agreement on exact revision. Recheck stock/terms, supersede claims, commit revision, refund ceiling/parts or extra-payment intent in one transaction. | No answer → hold. Changed terms → new proposal. No items → cancel/release and refund full amount collected. Increase requires express consent, not automatic debit. Replayed jobs cannot reopen a cancelled/expired order. |
| Packing / cancellation race | Both lock same purchase. Only assigned godown packer completes for own/consolidated route; only authorized supplying shop completes a direct order. Require no hold, current revision, required line receipts and checklist. For own stock, record bin and picked quantity while retaining the hold. Issue once at packing completion (cleared and held both fall; append one negative stock_entry). If cancel wins while picked, keep the bin units held until inspection: re-shelve then release, or decrement cleared and held and increment quarantine atomically. Neither path is a rider return. Shop-direct completion and order cutoff commit together. Winner records completion **or** cancellation, release of unused claims/slot, closed requests, refund authority and any return legs. | After cutoff expose support, not ordinary cancellation. Partner goods already picked up for consolidation: pickup is **not** cutoff. On cancel stop onward dispatch, preserve current holder until return recipient acknowledges quantities. Returned/damaged units enter quarantine; authorized inspection of condition, batch/expiry and ownership precedes clearance or recorded disposition. Retry cannot restock/refund twice. |
| Assignment / delivery | Lock purchase/task. Reassignment closes old assignment, creates new one, increments version. Delivery checks same current rider/version, actual custody, code and payment evidence under lock. Normally verify proof before taking cash. If cash has physically changed hands, commit the actual receipt under the tender lock even when proof fails: do not roll back money with the failed delivery command. On subsequent valid proof, reuse the receipt, consume code and record successful handover/custody and delivered_at atomically. A physical cash return needs a separately evidenced, receipt-linked refund and corresponding reduction of rider liability, not deletion of the receipt. Already-recorded collection is not collected again. | Stale rider denied including cached reference/replay. Wrong OTP commits failed attempt/count, no delivery. If cash physically collected before failure, keep liability. Pending doorstep UPI: record attempt/custody, rider may leave with parcel; manager reconciles before any further collection. Late verified UPI does not deliver; new physical attempt still needs valid proof. |
| Callback and late success | Verify provider-prescribed signature, account, reference, amount, currency and status. Durable inbox before ack. Worker locks purchase/tender, inserts actual receipt by external transaction key, applies at most remaining due, updates inbox and queues follow-up together. | Same event or second event for same receipt → one effect. **Different successful receipt** → record actual extra funds unapplied for reconciliation/refund, not another sale. Late success after cancellation: record/refund once; after expiry reconcile with customer, never recreate stock claim. |
| Refund and wallet | If wallet can change, lock customer first; then lock order/case, tender and original receipts; validate remedy against affected line quantities and previous authorized/settled adjustments, freeze case ceiling and record seller/tender attribution. Pending + settled parts must not exceed case limit **or** refundable original receipts. Reserve by inserting parts before provider calls. Record each definitive outcome; a wallet restoration and its unique entry commit together. Before enabling split tender, hold wallet funds on the pending wallet tender under customer lock (available = posted balance minus live holds); capture once into wallet_entry when required payment is verified and order valid. Release on cancellation/expiry. Late UPI cannot capture a released hold. | Concurrent/partial refunds cannot spend same room twice. After timeout keep pending; failed parts release room only on definitive failure, retry outstanding portion only. Aggregator defaults to original tender; record express eligible alternative. No default cross-seller redemption or forced store credit for cash. |
| Manager cash close | Lock cash receipts and current handover; check same rider and actual money received, sum of matches ≤ physical acknowledgement, cumulative matches ≤ original collections (net of linked reversals). Insert handover, matches and audit once. Compare shift collections with actual signed acknowledgements, show shortages and unmatched excess. | Rider declaring collection creates liability only; valid delivery OTP cannot acknowledge manager cash. Repeat same physical handover reference returns same record. Short amount leaves difference with references. |

**Worker protocol:** insert outbox job with unique economic/business effect key alongside originating writes. Lease due rows in a short transaction; call external service with stable operation reference outside it. Increment claim_generation on each lease. Complete only while the same generation still owns a valid lease; stale workers cannot overwrite a later result. Commit result and derived postings once. Crash after remote success → query provider or retry via documented provider idempotency before another external effect. If ambiguity cannot be resolved automatically, park/alert; do not retry a payout blind. Periodically compare external statements with inbox/receipt/refund records. No exactly-once network guarantee.

## Synthetic traces and planned evidence

Amounts below are illustrative; store integer paise. These are test oracles, **not executed tests**.

| Trace | Expected committed facts |
|---|---|
| Own-stock COD and cash close | Verified C accepts Q1, one ODE pack ₹120 + ₹10 immediate fee = **13000**. Lot L: cleared 1, held 0 → held 1. One purchase, one seller group/line, R1 two charges allocated to one COD tender, **no receipt**. At packing completion: reservation consumed, cleared=held=0, stock entry −1. After that, rider A receives custody. At doorstep valid code and actual receipt 13000 complete delivery; A holds 13000. Manager receives 12000 and matches 12000 → **1000 short**, unchanged by replay. No invented issuer for fee. |
| Mixed order | Q2 → one purchase with ODE/A/B groups and eligible goods 12000/5000/4000. R1 goods 21000 + one 500 fee = **21500**. Show partner-delay notice immediately. After acceptance, holds and required prepay, two shop pickups → godown receipts for every approved partner line → one final task. Three seller goods bills; unassigned fee separately identified, not a fourth sale or guessed seller posting. A single partner sellable unit instead uses shop packing and direct handover (D01a working interpretation). |
| Agreed prepaid shortage | Original ODE 10000, shop A 16000, fee 0. Wallet 4000 against ODE only; verified UPI 22000 covers ODE 6000 + A 16000. One physically missing ₹30 shop unit: alert, hold and call. On agreement release its unused claim; record the verified loss as an inventory correction so missing stock is not reoffered. No stock movement merely for a fee or refund. Agreed R2 ODE 10000, A 13000, fee 500 → **23500**. Seller goods delta **−3000**, single fee delta **+500**, customer refund **2500**. Illustrative R2 wallet 4000 unchanged; UPI applied to R2 charges 6000 + 13000 + 500 = 19500; one refund_part against 22000 original UPI receipt. Pure UPI gives same 26000 − 23500 refund. Neither netting fee against shop payout nor a tender priority is approved. |
| Cancellation / reassignment | Consolidated pickup recorded, godown packing incomplete: cancel winner leaves return task and no final dispatch. Returned quantities remain non-sellable until inspected. If all lines received and pack completion wins, no cancellation refund. Separately replace A with B on an active task; A loses detail/write access, B gains only needed fields, A's previously collected cash still belongs in A's close. |

### Acceptance mapping

| [PRD §9](PRD.md#9-acceptance-cases-and-release-evidence) | Planned API/integration or operational assertion |
|---|---|
| AT-01, AT-02 | App/web same verified identity and language choice; guest verification retains cart, inactive zone denied, closing/flexible slot respected. |
| AT-03, AT-04, AT-12 | Exercise all paise boundaries in [testing strategy](TESTING.md), excluded/sold-out add-on and restricted account on both channels; compare accepted charge snapshot, leave positive ordinary fee unchanged. |
| AT-05, AT-06 | Direct vs consolidated receipts; synchronize last-unit own-stock claims and competing shop accepts. Duplicate/late accept cannot release preparation. |
| AT-07, AT-10 | Inspect exact shortage revision, no-answer hold, release/refund on all-removed; race cancellation vs packing at shop and godown, verify no double stock or money effect. |
| AT-08, AT-09, AT-11 | Duplicate/delayed UPI, interrupted handover, manager cash receipt, split refund replay; approved change-of-mind ₹110 goods refund preserves ₹10 delivery fee. Require actual provider sandbox evidence for external behaviour. |
| AT-13, AT-15 | Direct API/list/download denies other customer/seller and old rider; new cart uses changed prices, issued bills unchanged; short handover visible. |
| AT-14, AT-16 | Use delivered retained quantities per verified customer/SKU and distinct dates, not callbacks or seller bills, for repeat suggestions/cohorts. Exclude cancelled/fully returned lines; one mixed order counts once and reconciles to 21500 paise. |

Additional planned checks: same key/different input, multi-SKU rollback at final lot, true second receipt, stale outbox job after expiry, partial refund interrupted mid-operation, repeated return inspection, commercially mismatched but scan-safe invoice, cross-customer product-request denial. Verify both HTTP outcome **and** durable rows; keep trace references and failed evidence. No provider, DB or application run is part of this design.

## Privacy, operations and change management

**Database controls.** Keep DB private; enforce typed bounds, referential integrity, uniqueness and transaction guards independently of presentation. Use parameterized statements, allowlisted sort/filter columns and bounded queries. Separate schema-owner/migration credentials from the runtime writer. Worker account claims jobs and invokes only the relevant guarded writes; callback ingress can insert authenticated inbox records, not mark orders paid. Reporting reads minimized views, not raw identity/bill tables. Restrict audit writer to append, separate restricted reader/backup roles. A modular release does not require a DB login per human. Optional row policies can reinforce seller scope; do not use them as a substitute for tested projections.

**API controls.** Require authenticated role, resource, assignment and state on lists, detail, exports, downloads and background actions. Rider active pickup: origin/items only; last mile: necessary address/contact/amount, never retrievable delivery code. Clear contact from completed/reassigned views. Partner collection screen has own lines only, no customer phone; separate invoice projection only as needed. Packer gets assigned checklist and manager-connected shortage call, not full address. Support acts through related case, cannot mark payment verified. Privileged MFA and scoped approval checks apply even if a DB FK is valid.

**Operational controls.** TLS in transit; encrypt disks, backups and private objects. Inject credentials and keyed lookup/verifier/encryption keys from separate protected management, not database tables or client; rotate with versioned ciphertext/digest migration. Rate-limit login/delivery OTP attempts and resends; avoid plain hashes of low-entropy codes. Do not log phone, address, OTP, session token, bill files, private URLs or raw callbacks. Audit sensitive actions with actor/time/reason/order, including consent, grants, invoice adjustment and cash receipt. Validate upload type/size/content, quarantine before serving, authorize viewer at download time. Commercial matching independently checks issuer, charges, number, revision and amount. A passing malware scan proves none of those.

**Retention and recovery (D08a open).** Verify deletion requests; revoke sessions, erase short-lived secrets and unnecessary address/contact fields or cryptographically erase scoped ciphertext; retain pseudonymous anchors and restricted financial facts where required after qualified review. Do not cascade deletion into orders, seller invoices, refunds or cash evidence. Agree retention per data class, backup expiry, data-loss and recovery-time objectives. Maintain isolated encrypted backups of DB and versioned invoice files; test restoration to isolated credentials with workers/notifications disabled. Compare row relationships, object checksums, order/charge/tender sums, physical stock/custody and rider balances. Reconcile post-backup provider/physical actions, replay deletion restrictions and unresolved inbox/outbox work before re-enabling collection/dispatch. Never infer that restoring a DB reverses a real transfer.

**Compatibility and expansion.** Add nullable columns/new relations first; dual-read or write compatibly where necessary, backfill in restartable keyed batches from recorded facts, verify counts/sums and orphan/tenant checks, then validate constraints and switch readers. Do not backfill unknown fee issuer or historical eligibility from current settings; retain unknown with review status. Rehearse with synthetic old/new data and interrupted backfill. Roll back compatible code/read path, preserve posted money, correct via linked entries; destructive cleanup needs separate approval. Extend zone/site-scoped grants and balances for a second area/godown; if fulfilment spans several godowns add per-site groups/checklists before changing the one-final-delivery invariant. Do not partition by seller in a way that splits one order transaction.

## Milestones by observable outcome (proposed)

| Milestone | Observable outcome | Constraints first needed here |
|---|---|---|
| M1 · Accept one immediate own-stock COD quote | A verified synthetic shopper gets one received purchase, one effective bill with one fee, one stock hold and cash **due**, never a payment receipt. | See exact fixture, write set and enforcement matrix below. No login implementation, packing, bill files, cash postings, providers or worker required. |
| M2 · Pack or cancel | One winner at packing cutoff. Picked units in a named bin remain unavailable on cancellation until inspected; ordinary untouched holds can be released immediately. | Checklist uniqueness, lot movements with unique effect keys, order lock for packing/cancel, case/notice and audit scoped to assigned exception. |
| M3 · Deliver and close cash | One current rider, evidenced custody and OTP, one actual collection independently of delivery success; manager records actual amount. | Active assignment uniqueness, order-bound proof, receipt source key and tender lock, handover/match bounds. Reversing a mistaken handover appends a linked reversal with opposite effective matches, at most once per original, reopening the outstanding amount without another collection. |
| M4 · Fulfil partner lines and issue bills | Shop claims from verified shared stock, direct or consolidated route follows effective revision; return leg accounts for actual holder, qty and destination without changing seller. | Versioned preparation release, same-order custody line and assignment checks; direct shop/order cutoff atomic. Scope call access to case assignee; revoke on reassignment. Before publication check seller/charge/revision and cumulative billed quantities across revisions: a carried-forward line is not another sale. Link replacement to superseded bill and credit note to original and approved remedy. |
| M5 · Settle electronic money | Delayed, repeated and genuinely distinct receipts reconcile; refund reserves cannot exceed original paid portions or agreed remedy. | Provider account/event and transaction uniqueness, retrievable verified evidence, guarded wallet hold/capture/release, receipt-level refund and payout controls. Introduce worker generation/lease checks with first external effect. Issuer, funding and cross-seller credit still open. |

### M1 fixture and exact write set

Use a verified synthetic principal supplied by the test harness, **not** a public endpoint that trusts a submitted customer ID. No real credentials. One active service zone, one open immediate capacity bucket, one ODE godown, one unexpired sellable SKU, ordinary account, INR, no promotion or wallet. Quote exactly one eligible unit at 12000 paise, fee 1000, total 13000. Proposed versioned quote terms include line offer, seller, label/pack, qty, unit/discount/eligibility, mode/slot, fee and total; revalidate using the same pricing function that materializes charges. If changed or expired, return revised-cart action, never substitute silently.

| Role in M1 | Complete list of relations for this slice |
|---|---|
| Seeded/read | principal, customer, zone, seller, site, product, sku, offer, policy, cart_item, quote. Include principal/customer, offer/seller, site/zone and cart ownership relationships even in a single-customer fixture. |
| Seeded and changed | cart (consume once), slot (book one), lot (increase held by one, cleared unchanged). |
| Created on first success | command_result, purchase, seller_group, order_line, revision, charge, reservation, tender, allocation. One row each except **two** charges (goods/fee) and **two** allocations to one pending COD tender. The command result and committed rows supply the immediate acknowledgement. |

A rejection contributes **zero** rows to the success set, zero slot/hold increments, no cart consumption, no receipt, invoice, stock issue, notice, job or outbound action. A replay after success contributes **zero additional** rows or increments; it returns the original authorized purchase. Later phase tables need not exist to prove that no such effects occur. No new customer or order is made merely to warn a guest: on add, reopen and submit, revalidate each cart line for the owning guest token or verified customer, show a scoped in-app unavailable/quantity warning, and require correction before checkout. After purchase use an order notice, shortage hold and assigned call case instead. Cart binding does not imply a one-open-cart rule or automatic merging.

For the proposed COD cap, count active COD purchases through existing purchase/tender rows under the customer lock, after committed replay lookup and before a new booking. No counter write or new table in M1; configure a synthetic threshold only. See [M1 API](API_SPEC.md#m1-accept-an-owned-quote-for-immediate-cod).

### M1 enforcement matrix

Proposed relational guards, not SQL already deployed. Lock ranks: **K** command-key claim → **C** customer then cart → **P** purchase → **Z** zone/slot → **O** offer IDs ascending → **L** candidate lot IDs ascending. Skip unused ranks; lock new purchase inside the transaction and check immutable parents before committing. FK/U/CHECK reject invalid individual writes; guarded commands validate set-wide rules before commit. Use declared scope columns below as additional non-null implementation columns where carried. Disallow direct bypass writes by the runtime role.

| Invariant and participating columns | Enforcement and lock order | Retry outcome | Failing test (planned) |
|---|---|---|---|
| Authenticated principal owns quote/cart: customer.principal_id, cart.customer_id, quote.cart_id/customer_id, purchase.quote_id/customer_id/slot_id | At C check actor, cart ownership, immutable quote ID, matching request/quote/live cart version and quote expiry and cart.state=open. U quote(id,customer_id,slot_id); matching non-null composite purchase FK. Verify quote customer against cart under C. | Reauthorize lookup; no cross-customer result. | Customer B submits A's quote or supplies another slot: reject without writes. |
| One cart submission even with two valid quotes: cart.id/version/state, quote.cart_id/cart_version, purchase.quote_id | K→C; U purchase.quote_id **plus** conditional open→consumed at expected version. Both quote IDs contend on same cart. On consumed cart resolve winner via purchase joined to quote.cart_id, never create again. | Same input/key returns winner; a losing different quote/key gets consumed conflict and owner-scoped reference, not success for unaccepted terms. | Submit Q1 and Q2 for one cart simultaneously from app/web: never two orders. |
| One command effect: command_result.actor_id/operation/client_key/input_digest/order_id | U(actor_id,operation,client_key), claim at K; digest includes operation target and validated input. Contender on same key waits/retries after commit or rollback per [M1 API](API_SPEC.md#m1-accept-an-owned-quote-for-immediate-cod); result and effects commit together. | Same digest returns original; different digest conflicts. | Drop response after commit, retry; then change payload with same key. |
| One source seller per purchased line: seller_group.order_id/seller_id, order_line.group_id/offer_id/seller_id, offer.seller_id | P→O; U seller_group(id,seller_id) and U offer(id,seller_id); both composite line FKs share seller_id. U(order_id,seller_id) group. | Same command reuses line, never creates a new issuer. | Attach shop B's offer to ODE's group: reject. |
| Only matching eligible lots held: reservation.line_id/lot_id/offer_id/qty, order_line.offer_id, lot.offer_id/site_id/cleared/held/expiry | O→L; U order_line(id,offer_id), U lot(id,offer_id); two matching composite reservation FKs. Check qty>0, 0≤held≤cleared, eligible site and expiry through promised delivery date in Asia/Kolkata, conditional hold and U(line_id,lot_id,generation). Before commit, for each accepted own-stock line require quote quantity = effective goods charge.qty = sum of that line's active initial reservation.qty across eligible lots; reject missing or extra lines/holds. Basket-wide sums are insufficient. | Recompute after locks, no second hold. | Try another offer's lot or concurrent last-unit claims. With two units billed across two lots, omit the second hold: reject and roll back purchase, fee, slot booking, allocations and first hold. |
| Only feasible capacity: purchase.slot_id, slot.closed/booked/capacity, zone.active | C→Z; check achievable in-hours delivery, unexpired window and active/open and conditionally increment booked≤capacity. Closing forbids new bookings, does not cancel promises. | Replay never books again. | Close bucket or fill last space before submit: no purchase or hold. |
| One effective bill: purchase.effective_revision_id, revision.order_id/id/seq/previous_id/state | P; U revision(id,order_id), same-order pointer FK (effective_revision_id,purchase.id). Require non-null agreed pointer at commit. For later revisions compare previous_id to locked pointer before switching; initial predecessor alone may be absent. | Same switch already done → original result; stale predecessor → conflict. | Two proposals based on R1: after R2 wins, other cannot become effective even if seq is higher. |
| Exactly one fee; goods from same order: charge.revision_id/line_id/kind/order_id, revision.order_id, order_line.group_id | P; composite FK to revision(id,order_id) with matching U; for goods validate line→group.order_id under same guard. CHECK goods requires line and no fee issuer; fee requires no line. Filtered U(revision_id) for fee and U(revision_id,line_id) for goods. Commit validates one fee and all accepted goods. Never rely on a nullable composite FK to skip a mandatory relationship. | Same revision returned. | Missing fee, second fee, null goods line or another purchase's line: reject whole command. |
| Quote and tender conserve paise: charge.qty/unit_paise/discount_paise/net_paise, revision.total_paise, allocation.charge_id/tender_id/amount_paise, tender.order_id/expected_paise | P; arithmetic/range CHECKs, U(charge_id,tender_id), same-order tender guard; sum accepted charges = revision total = pending COD amount; allocations cover each charge once. Read effective revision only. | No new allocations, receipt or charge on retry. | Submit 13000 due with 12999 allocated, or allocate another order's tender: reject. |

For staged parent creation, a null effective pointer is valid only until first revision insert and pointer update **in that transaction**. For optional parent keys elsewhere use all-null or all-present checks when multiple nullable columns describe one relationship. A fee's missing goods line is intentional; its required revision/order FK still applies.

### Verification gates after M1

- **Picked goods and cash (Hydrogen 2, 4, 6):** cancel a picked bin before pack completion; expect no issue and no resale until inspected. Separately collect ₹130 and fail OTP: one actual receipt, outstanding rider ₹130, no completed delivery or manager receipt. Retry valid handover with same receipt, manager accepts ₹120 → ₹10 outstanding. Reverse that mistaken acknowledgement once → ₹130 outstanding again. Wrong proof with no cash physically received → zero receipt. Returned cash requires its own evidenced movement.
- **Revised bill (15–17):** preserve both stock and money histories in the ₹260 example above. Also remove ₹1 from ₹99 eligible: goods ₹98, fee ₹20, total ₹118 instead of ₹109; no packing or ₹9 collection without agreement. If removed ₹30 of ODE goods was entirely wallet-funded and remaining ₹230 partner goods paid by UPI, the illustrative alternative restores ₹30 to wallet and leaves a separate ₹5 fee due for expressly agreed collection. Store refund entitlement against the original wallet receipt and the new fee allocation/intent independently. Do not post a net ₹25 wallet refund or treat this as approved allocation policy. No goods left → full unfulfilled-order refund.
- **Access, reporting and recovery (9–10, 12–14, 18–20):** retain actual delivery time, line SKU, delivered qty via custody and later remedy deltas; group by verified customer and distinct retained purchase/date, not bill count. Use historical display label/language in bills. Define restricted acquisition-cost basis before contribution reporting. Before search/serviceability launch, test localized aliases and manual locality mappings; before release, exercise saved addresses, starter list, coupon use and incident review where required. Use synthetic query plans before adding speculative indexes. Restore drill must reapply erasures/key revocations and session invalidations before reopening access.

## Proposed first implementation issue — accept a synthetic own-stock COD quote

**Outcome:** through the approved checkout entry point, convert the M1 fixture into the exact committed write set above. Transaction ends at “received, COD due”; packing and real cash collection are not part of this issue.

**Acceptance tests to run on a disposable database (not run here):**

1. Apply the initial migration to a clean database, run the migration runner again without additional effects, and load the fixture. Submit at ₹120 → goods ₹120 + one ₹10 fee, one hold, no receipt. Compare every committed row and projection to M1.
2. Run each matrix negative, including direct invalid FK writes and an injected failure after reservation but before commit. No abandoned command success, order rows, slot increments, holds or outbound effects.
3. Synchronize two distinct carts on one last unit; exactly one succeeds. Repeat with two eligible lots and two available units: both can succeed. Test reversed multi-SKU input, earliest dated lot depleted, undated lot last, and later SKU shortage rolling back earlier holds.
4. Synchronize two still-valid quotes for one cart, then retry a lost response. Assert the one winner, original authorized reference and zero additional rows. Reopen an unavailable guest-cart line: show warning, do not create an order.
5. Unit-check ordinary immediate boundaries in paise (9899, 9900, 19999, 20000, 24999, 25000 → 2000, 1000, 1000, 500, 500, 0); excluded ₹30 added to ₹98 eligible leaves fee ₹20. Free flexible delivery remains a launch requirement, not a second mode in the M1 checkout fixture.

**Implementation boundary:** Haras approved the M1 engine, local setup and command under D05a. The [Windows runner](../README.md#run-the-synthetic-m1-checkout-on-windows) applies the initial schema and [M1 checkout guards](../m1/migrations/0002_checkout_guards.sql). A submit result seals the initial write set; later fulfilment/revision commands must not append new original charges or claims to that bill. The follow-up migration backfills quote zone and result customer from existing parents and validates the composite FKs. Recreate a disposable cluster for rollback; no production upgrade, historical-data repair or later workflow is approved.

**Can wait:** OTP vendor, app distribution, real service areas/slots and expiry policy, partner acceptance procedure, discount rounding beyond this undiscounted fixture, restricted-account replacement fee, fee issuer, refund terms and funder, wallet/UPI provider, cash payout and settlement contracts, reporting and recovery objectives. Gate their own features or live operation on approval. Neither customer surface is removed from launch scope.
