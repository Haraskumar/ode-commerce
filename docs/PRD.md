# ODE Commerce | Product requirements for the Gujarat pilot

**Version 1.1 · 7 December 2026 · Haras, product owner · `docs/PRD.md`**

Launch a customer app and a website for doorstep delivery in one selected area of Gujarat: Bayad (Aravalli) or Ode (Anand). A customer places one order across godown and local partner stock. **ODE sells and bills for its own goods. Each partner shop sells and bills for its own items.** ODE coordinates collection, delivery and customer support across the whole order. The primary measure of success is whether customers come back and buy again.

This pilot baseline incorporates the founder's decisions. Section 9 gives the acceptance cases. Section 10 records the operating assumptions and commercial terms still to settle.

## 1. Customers, purpose and launch scope

The primary customer is a household in the selected area restocking groceries, snacks, personal care, stationery or household essentials. The customer needs to see what is available, what delivery will cost and when the full order can arrive. The operating team needs to know who has each item, who can change the order and who holds the customer's payment.

| Surface | Required at launch |
|---|---|
| Customer mobile app and website | Two customer entry points with the same catalogue, prices, stock, language choice, wallet and order history. Deliver an installable customer app. Android is the working mobile platform from the original draft. |
| Rider | Private, mobile-friendly login with the full collection, delivery and cash workflow. A signed, private Android app is optional within the ₹2,000 rider-app budget. Use web login if the incremental cost exceeds ₹2,000. Web is the planning baseline while cost is unknown. |
| Godown, partner, admin and support | Mobile-friendly packing and vendor portals, an admin dashboard, and a scoped support view. A manager can cover support during the pilot. All clients share one backend. |
| Service area and time | Start with one household. The target is to enable the selected pilot area within 2–3 days of the first household pilot. The manager activates areas as coverage is verified. Delivery operates daily from 6:00 am to 10:00 pm, India time. |

**Pilot scope** includes guest checkout, three languages, one godown, approved partner shops, immediate and flexible delivery, billing, customer notifications, packing, rider assignment, refunds and repeat-purchase measurement. WhatsApp order entry is deferred. The shortage-confirmation phone call is part of launch.

**N1A local foundation (19 December 2026).** The owner provisions one selected site per console run, its shops and terms, shared catalogue identities, prices, MRPs, listing and verified ceilings. Vendors independently report indicative stock. Test site and seller IDs, not names, for access. Existing checkout still validates the selected locality against that site's zone. No launch location or live operating limits are chosen by this rehearsal.

**Longer-term scope** includes additional towns and godowns, assisted order entry, iOS distribution if chosen, live rider GPS, route optimization, barcode automation, advanced vendor settlement, loyalty, voice search and demand forecasting. Use configurable zones, warehouse and vendor scopes from the start. Future locations and features have no launch dependency.

## 2. Customer journey and the checkout price

1. **Choose a language.** On first visit, offer **English · ગુજરાતી · हिन्दी** before shopping. Remember a guest's choice on that device and a verified customer's choice in their profile. Language can be changed in settings. Cover product names, checkout, delay notices, payment, tracking and support in all three languages.
2. **Find an item.** A guest can browse categories and search by name, brand or common local alias, for example *soap*, *sabun*, *સાબુ* or *साबुन*. Show variant, pack size, image, MRP, selling price, availability, applicable product/seller details and a realistic delivery estimate. Label partner-sourced items that require confirmation. If a SKU is unavailable from every eligible source, disable **Add**.
3. **Verify at checkout.** Keep the cart while the shopper verifies their mobile number by OTP. Accept a house/street or locality, landmark and contact instructions, with optional map pin and manual address entry. Check the address against active coverage. The verified guest can retrieve the order, delivery code, invoice and eligible refunds on either channel. Profile settings support saved addresses, language, privacy preferences and account-deletion requests.
4. **Choose delivery.** Immediate delivery shows a capacity-based estimate that includes partner preparation, pickups and consolidation. Flexible delivery lets the customer accept an available window **within 24 hours** for free. Show the actual date and time range before confirmation. Both options respect operating hours. Offer a later valid time when an immediate delivery cannot fit.
5. **Review and pay.** Immediately before payment or the final COD confirmation, display prominent, optional **Add to this order** suggestions. Examples are a ₹30 ice cream cone or a ₹20 packet of namkeen. Show price, quantity, availability and fee eligibility. A tap adds the item and updates the bill. The customer can skip the offer or remove the item. Apply any eligible coupon and display the item subtotal, discounts, delivery fee, wallet credit applied and amount still payable.
6. **Track and reorder.** Show order receipt, confirmation, sourcing/preparation, out for delivery and delivery outcome in plain language. From one order page, the customer can download each seller's bill, contact support, request an eligible cancellation or return, and reorder at current availability and prices.

### Delivery fee on the current bill

Base the fee on the **eligible merchandise subtotal**. The proposed calculation adds the current selling amounts of eligible items after item discounts and their share of any order discount. Wallet credit pays part of the bill and leaves this subtotal unchanged. The manager marks which SKUs count. Label excluded items before payment and include their price in the bill.

| Delivery choice | Eligible subtotal on a nonempty order | Delivery fee |
|---|---:|---:|
| Immediate | Below ₹99 | ₹20 |
| Immediate | ₹99 to below ₹200 | ₹10 |
| Immediate | ₹200 to below ₹250 | ₹5 |
| Immediate | ₹250 or more | ₹0 |
| Within 24 hours | Any eligible subtotal, including zero | ₹0 |

Exactly ₹99 qualifies for ₹10 delivery. Compute one fee across all sellers' eligible items in the order. There is no pilot minimum basket specified. An empty order cannot be submitted. Calculate in integer paise and use the same quote for the app, website, packing adjustment and order summary.

| What the shopper does | Eligible amount | Merchandise | Fee | Final bill |
|---|---:|---:|---:|---:|
| Starts with ₹240 of eligible items, immediate delivery | ₹240 | ₹240 | ₹5 | ₹245 |
| Adds a ₹30 cone flagged as excluded in this example | ₹240 | ₹270 | ₹5 | ₹275 |
| Adds ₹20 of eligible namkeen to the original ₹240 basket | ₹260 | ₹260 | ₹0 | ₹260 |

The manager will supply the actual excluded-products list. Section 6 covers the price shown to a customer whose free-delivery privilege has been withdrawn.

## 3. Sourcing, routing and status

The pilot uses **Option C** from the founder review. Each SKU can come from the godown, approved partners, or either source. Show the selling party on each checkout line and preserve it through packing, invoicing and any refund. Reserve available godown stock atomically. A partner sees its own fulfilment request, accepts or rejects it, enters preparation time, marks the items ready and confirms handover. A shown partner quantity is provisional until that shop accepts. Known unavailable quantities cannot be ordered.

| Basket after sourcing | Physical path | What releases it for delivery |
|---|---|---|
| Godown stock only | Packer picks, checks and packs at the godown. One assigned rider takes the package to the customer. | Packing checklist and rider handover. |
| One eligible partner shop, any supported products/quantities | After vendor acceptance, a rider collects the prepared item from that shop and delivers it directly to the customer. | Vendor marks ready, rider verifies item and quantity and records pickup. This route skips the godown. |
| Multiple partner shops, or own-stock plus partner goods | Collect the accepted partner items from each supplying shop and bring them to the godown. Combine them with any own-stock items. After receipt and packing, assign **one** rider for the customer delivery. | All customer-approved items accounted for, quality and quantities checked, package ready. Collection tasks can be assigned earlier. |

Under the owner-approved D01 revision, verify every offer and quantity at the direct shop and rider handover. Do not split a mixed-seller checkout or dispatch it directly.

**What the customer sees.** Label the possible partner delay on the product, in the cart and at checkout. Once a mixed order is submitted, immediately show **Order received** with a separate payment status and the message *“The partner shop needs time to confirm and prepare some items. We'll update your delivery estimate here.”* Show a revised estimate when the shop responds or misses its preparation time. Confirm the order only once stock and required partner acceptances are secured and any required prepayment is verified. Customer messaging must distinguish a receipt from a confirmation.

**What the team tracks.** Keep the main order, each vendor request, stock reservations, collection tasks, last-mile assignment, payment, refund and cash handover as distinct records. An order may be delivered while the rider still holds its cash. Timestamp acceptance, pickup, godown receipt when applicable, packing, dispatch and delivery. A late or declined vendor request alerts the manager. If an alternative would change the seller, item or price, show the revised offer and obtain the customer's agreement. Update the ETA when timing changes.

## 4. Stock shortages, customer consent and packing

| When stock changes | Required behaviour |
|---|---|
| Before adding or submitting the cart | Block unavailable quantities. If a saved cart has gone stale, identify the affected line and alert the shopper automatically in the app or website, including on reopening a guest cart. Require an updated cart before checkout. |
| After order receipt, including a vendor rejection with no available alternative source | Send an automatic, persistent customer alert in their chosen language. Also send push when enabled. Put the affected order on hold and show a warning to the assigned packer. A direct vendor order still gets an exception owner. |
| Before packing the remaining items | The packer calls the customer about removing the item, substituting a specific alternative, or cancelling the affected order. Show the revised items, delivery fee, total and any payment difference. Record the decision, time and staff member. If the customer cannot be reached, keep the order on hold and escalate to the manager. |
| After the customer decides | Resume only with the agreed items and bill. Release unused reservations, reserve any replacement and send the revised bill. Collect an increase only after express agreement through a supported method. Queue any prepaid excess for refund. If all lines are removed, cancel, release stock and refund the full amount collected for the unfulfilled order. |

A packer can speak to the customer through an order-scoped call action or a manager-connected call. The packing queue need not expose a customer phone directory or residential address. A vendor may offer an alternative to ODE. Only the customer's recorded choice authorizes a substitution.

**Worked prepaid shortage.** An immediate order was paid at ₹260, all eligible, with ₹0 delivery. An unavailable ₹30 item leaves ₹230 of eligible goods and a ₹5 fee. The packer explains the revised **₹235** bill. If the customer accepts, refund **₹25**. The fee can sometimes increase the total after a removal. For example, reducing eligible goods from ₹99 to ₹98 changes the total from ₹109 to ₹118. Obtain approval for the ₹9 increase before collecting it or packing.

## 5. Payments, doorstep proof and cash handover

| Method | Evidence required | Completion and reconciliation |
|---|---|---|
| Prepaid UPI | Backend creates a payment for the current bill and verifies the payment provider's result. | Link the verified transaction to the order. If the app closes or the result is delayed, show pending and reconcile. Retries must produce one payment effect. |
| Cash on delivery | The assigned rider sees the exact outstanding cash amount and records collection at the doorstep. | Track cash held by that rider. The rider gives it to the manager, who acknowledges the amount received. Flag outstanding balances or differences at shift close. |
| UPI at the doorstep | Customer pays through the order-linked merchant UPI flow configured for the sellers in the basket. Confirm receipt through the backend/provider. | A customer screenshot or rider tap cannot settle the payment. A delayed confirmation remains pending and staff reconcile it before collecting again. Doorstep UPI stays out of the rider's cash balance. |

**One checkout, seller-issued bills.** Give the customer one order reference, one payable total and one delivery fee. ODE issues the bill for ODE-owned lines. Each partner issues its own bill for its lines, including on a direct delivery. A partner can upload its bill or issue it through its own portal. The order page lists every issuer and document. Record line discounts, payments, seller amounts due, adjustments and refunds against the correct seller. The sum of seller goods totals and the single delivery charge must reconcile to the order total before wallet or payment. Agree who invoices that delivery charge and use a provider that supports the chosen multi-seller collection and settlement flow.

Show the **delivery OTP** in the customer's app and on the verified order page for website guests. The customer shares it at handover. Verify the code against the order and the assigned rider. Use a separate code from checkout login. The rider cannot retrieve the customer's code. Complete delivery once after valid proof and the required payment evidence. A return visit or retry must not create a second payment or delivery.

If an attempt fails, the rider records the reason, time and package custody in their app or website. The manager arranges a reattempt or a return to the godown. The customer receives an update. An unverified OTP, unavailable customer or pending payment leaves an exception for follow-up. If the network drops during a handover, show a pending action until the server confirms it.

## 6. Cancellation, returns, wallet and account restrictions

| Event | Customer outcome | Operational rule |
|---|---|---|
| Customer cancels before packing finishes | Self-service cancellation stays available **during packing**. On success, show cancellation, release stock and refund any amount collected for the undelivered order. | The cutoff is the recorded **packing complete** event at the godown, or at the partner shop on a direct delivery. Vendor acceptance, picking and packing start all precede the cutoff. Resolve a simultaneous cancellation and packing completion with one authoritative outcome. |
| Packing has finished | Close ordinary self-service cancellation. The customer can still contact support about a shortage, wrong item, damage or delivery failure. | Keep the packing event and any support resolution in the order history. A shortage that requires consent still puts fulfilment on hold. |
| Customer requests a return after delivery | For an approved change-of-mind return, refund the net amount paid for the returned goods. The original delivery fee stays on the delivered order. Show the refundable amount and destination. | ODE support opens one case. The issuing seller records the adjustment to its bill. A manager coordinates approval under the agreed return policy and records the goods' disposition. The original delivery record is preserved. |
| ODE or a shop supplied defective, wrong or misdescribed goods, or delivery failed | A support case determines the appropriate remedy, including any delivery-fee refund due. An unfulfilled, fully cancelled order has no delivery fee. | Keep customer-choice returns distinct from fulfilment failures. Review applicable remedies for the chosen seller model before publishing the policy. |

**ODE wallet.** Customers can use eligible refund credit on a later ODE order, including a verified guest using the same mobile identity. Show each credit, use and balance. Link each refund to the order, amount, reason and tender. A failed or retried refund creates a single credit or payout. Where an order used store credit and UPI, track the portions separately so the customer receives the correct total once.

For payments through a payment aggregator, refund to the original method by default. Offer an eligible alternative belonging to that payer only on their express instruction. Record that choice. For cash purchases, offer eligible wallet credit for the agreed merchandise refund and provide a support-assisted refund route when needed. Confirm the cash payout procedure before trading. [RBI Master Direction on Payment Aggregators, paragraph 10(f)](https://rbi.org.in/Scripts/NotificationUser.aspx?Id=12896&Mode=0)

Because partners sell their own goods, show where each credit can be spent before the customer accepts it. For ODE-issued closed-system credit, limit redemption to ODE's own eligible goods or services. Enable credit against a partner's bill only through an appropriate provider-supported arrangement. A shopper must still have a usable refund route when store credit is unavailable. [RBI Master Directions on Prepaid Payment Instruments, paragraph 2.1](https://rbi.org.in/scripts/BS_ViewMasDirections.aspx?id=12156)

Publish the return conditions, delivery charges, seller and complaint contact before purchase. India’s e-commerce rules address refunds for defective or misdescribed goods and certain late deliveries. Use the applicable seller or inventory-entity provisions when setting customer remedies. [Consumer Protection (E-Commerce) Rules, 2020, rules 6(3) and 7](https://consumeraffairs.gov.in/public/upload/files/E%20commerce%20rules_1732703966.pdf#page=11)

**Repeated cancellations or misconduct.** Keep a factual, order-linked history with the reason, reporting staff member and manager's review. The manager can apply prepaid-only ordering, removal of free delivery, or suspension. The decision and reason are visible to support. Explain the restriction and review/contact route to the customer. Exclude vendor delays, ODE shortages and justified complaints from customer-fault counts.

- **Prepaid only** removes cash and doorstep UPI. The outstanding order amount must be paid before fulfilment.
- **Loss of free delivery** covers both the ₹250 threshold and the 24-hour option. The owner has explicitly left the replacement fee open. Enable this particular restriction only once a positive fee is configured. Show the actual charge before checkout. Prepaid-only and suspension are independently available.
- **Suspension** blocks new orders for that verified identity. Preserve access to past orders, wallet/refund resolution and support. Record who applies or lifts each restriction.

## 7. Staff workflows and data access

These IDs continue the engineering starter's requirement register. Apply role, ownership, assignment and area checks on the server for every private operation, including lists, exports and notifications.

| Role and requirement IDs | Work the role can do | Data boundary |
|---|---|---|
| Customer · CUS-01–05 | Browse, verify, select language, order, track, download the bill, request support or a product, reorder and view recommendations. | Public catalogue plus own profile, addresses, orders, payments, delivery OTP and wallet. Internal costs and supplier terms are private. |
| Packer · PKG-01–02 | Open assigned picks, check shelf, batch, expiry, condition and quantities, receive vendor goods, call about shortages, record consent, finish packing, label and hand over. Receive failed-delivery returns. | Assigned items, custody and the customer contact action for the exception. Financial reports, unrelated orders and full addresses stay private. |
| Rider · RID-01–02 | Set duty status, acknowledge assigned tasks, collect at the designated shop or godown, verify handover, navigate, collect payment, submit OTP, report failures and settle own cash. | Only assigned active tasks. A pickup-only task shows pickup details. A last-mile task adds the required customer address, landmark, contact and amount due. Reassignment revokes the old rider's access. Completed history retains task outcome and settlement, with customer contact details removed. |
| Partner vendor · VEN-01–02 | Use an approved private account, maintain own availability, accept or decline own lines, report preparation time, mark packed/ready and confirm collection. Issue own customer bills and adjustments, and view own sales and settlements. | Own SKUs, prices, quantities, bills and payouts. Expose only billing fields the seller needs to issue its document. The collection screen has no customer contact details or other sellers' lines. |
| Manager and owner · ADM-01–06 | Maintain catalogue, offers, stock, fee flags and batches. Allocate staff and monitor coverage, partner requests and exceptions. Issue ODE's bills, link partner-issued bills, review refunds, reconcile cash and export permitted reports. | Manager is limited to authorized business scope and approval authority. Owner controls privileges and policy. Both leave an audit trail for money, inventory adjustments, fee changes and restrictions. |
| Support · SUP-01 | Locate an order for a ticket, communicate a delay, provide its reference number and status, request a refund, escalate or resolve the case. | Ticket-related customer/order fields only. Approval limits are assigned separately. Support cannot independently edit prices, verified payments or unrelated accounts. |

**Inventory and administration.** Give each saleable pack or variant a SKU. Support catalogue import, sell price, purchase cost, source, service area, quantity, reservation, shelf and applicable batch/expiry. Sellable own stock excludes reserved, expired and damaged units. Apply first-expiry-first-out where relevant. Record receiving, damage, reversals and authorized adjustments. Snapshot the order's price, discount, fee rules and item eligibility so staff can explain an old bill after prices or policies change. For a stock change, recalculate using the agreed price/rules for that order and its revised quantities.

For daily close, reconcile each partner's invoiced sales, refunds, contractual deductions, payouts and balance due. Compare cash physically received with the rider's recorded collections, and provider receipts with electronic payments. Give the manager a list of differences with the order and transaction or handover reference for each amount.

## 8. Recommendations and pilot measurement

**First order.** The manager supplies an ordered starter list of locally relevant items. Display items available for that customer's location. With one retained purchase of an item, offer **Buy again** and keep using the starter list where personal history is insufficient.

**After repeat purchases.** Estimate each customer's repurchase interval separately for each SKU, using the time between consecutive delivered purchases on distinct dates. With two dates, use the observed gap. A simple pilot rule for a longer history is the median of consecutive gaps. Rank available items as their next expected purchase approaches. For example, buying the same item on day 1 and day 8 makes about day 15 a reasonable next suggestion. Cancellations, fully returned items and retries do not generate purchase events. These rules can run without a paid AI service.

| Metric | Definition and use |
|---|---|
| **Repeat purchase rate (primary)** | Proposed window of 30 days. Of unique verified customers whose first delivered, retained order is at least 30 days old, count how many made a second distinct delivered, retained order within 30 days of the first. Divide repeat customers by eligible customers. A retained order has at least one item the customer kept. Combine app and website purchases for the same verified identity. Show the numerator and denominator. If the cohort is too young, display **Awaiting follow-up** and track repeat counts meanwhile. |
| Reliability | Track vendor acceptance/preparation time, shortages requiring calls, delivered orders within the estimate shown at checkout, failed deliveries, pending refunds and unreconciled rider cash. Keep the original ETA when a revised one is issued. |
| Checkout and economics | Track accepted add-ons among orders shown an offer, eligible basket value and delivery fees. Report all sellers' merchandise sales as gross merchandise value. For ODE's contribution, count ODE's net own-goods sales, agreed partner fees and any delivery revenue ODE retains. Deduct own-goods cost and variable payment, packing and delivery costs. Attribute discounts and refunds once to the party funding them. |

Track recommendation impressions, additions and fulfilled purchases with minimal customer data. The owner chose repeat purchases as the main success measure. The measurement window is proposed. There is no agreed percentage target or assumed sales volume.

## 9. Acceptance cases and release evidence

| Case and requirements | Scenario | Observable result |
|---|---|---|
| AT-01 · CUS-01, CUS-02 | New app installation and first web visit in each of the three languages | Language choice is available before shopping and persists. A guest can browse, verify at checkout and retrieve their order. Changing profile language updates subsequent order messages. |
| AT-02 · CUS-02, ADM-04 | Try an inactive address, an immediate delivery that would run past closing and a feasible 24-hour window | Inactive address cannot check out. The customer sees a feasible alternative time and its charge. Deliveries stay within the configured active area and operating hours. |
| AT-03 · CUS-03, ADM-04 | Ordinary immediate baskets with eligible amounts ₹98.99, ₹99, ₹99.99, ₹100, ₹199.99, ₹200, ₹249.99 and ₹250 | The respective fees are ₹20, ₹10, ₹10, ₹10, ₹10, ₹5, ₹5 and ₹0. A nonempty excluded-only immediate basket costs ₹20 to deliver. The same basket's 24-hour option costs ₹0. |
| AT-04 · CUS-03, ADM-06 | Skip an add-on, add an eligible item, then try an excluded or sold-out one | Skipping preserves the order. Adding updates the bill once. An excluded item leaves the eligible subtotal unchanged. A sold-out item cannot be added. |
| AT-05 · ADM-03, VEN-02, PKG-02 | Buy multiple units/products from one shop, then try a two-shop or godown-plus-vendor basket | Direct order has a verified shop-to-rider handover and no godown stop. Each consolidated order has a godown receipt for every partner line, one packed order and one final rider. Mixed checkout and receipt show the vendor-delay notice. |
| AT-06 · ADM-02, VEN-02 | Two customers try to buy the last own-stock unit, or a vendor declines or misses its response deadline | Only one godown reservation can succeed. The vendor exception alerts staff, updates the customer and triggers re-sourcing or customer confirmation. |
| AT-07 · PKG-01, PKG-02, PAY-01 | A ₹260 prepaid order loses a ₹30 eligible item after checkout | App alert and packer hold appear. The ₹235 revised total and ₹25 refund are visible. Packing resumes only after recorded customer agreement. No answer keeps the hold in place. If all lines are removed, release all stock and refund the entire payment. |
| AT-08 · PAY-01, PAY-02 | UPI confirmation arrives twice, a phone closes during payment, or a doorstep UPI result is late | One definitive provider payment, one order effect and no duplicate collection. The app recovers from pending. Doorstep UPI produces no rider cash liability. |
| AT-09 · RID-02, PAY-02, ADM-05 | A rider enters a wrong OTP, reports a failed attempt, then completes a successful authorized reattempt | First attempt leaves the package tracked and the order undelivered. The valid handover completes once. A cash sale appears as cash held until the manager records receipt. |
| AT-10 · CUS-04, PKG-02 | Cancel during packing, immediately after packing, and while packing completion is being recorded | During packing the customer may cancel. After completion they see the support route. Concurrent submissions produce one consistent outcome. Repeat on a direct vendor order. |
| AT-11 · SUP-01, PAY-01 | Approve a change-of-mind return on goods worth ₹110 with an original ₹10 delivery fee | Eligible merchandise refund is ₹110. Preserve the original bill and ₹10 fee. The chosen permitted refund route pays once. An ODE-fault complaint follows its own remedy review. |
| AT-12 · ADM-04, SEC-01 | Restrict a verified account, then attempt COD, doorstep UPI or a fee waiver on both channels | Prepaid-only removes both doorstep methods from checkout and rejects them on the server. An active no-free-delivery rule quotes the configured fee even on 24-hour orders and ₹250+ baskets. Activation requires the fee to be set. Suspension prevents new orders while support remains accessible. |
| AT-13 · RID-01, VEN-01, SEC-01 | A rider is reassigned, a vendor opens a mixed request, or a packer handles a shortage | Old rider loses customer detail. A vendor sees only its own requested lines. The packer can call about the assigned exception. Cross-role and cross-customer access checks also hold on direct API requests. |
| AT-14 · CUS-05, ADM-06 | Guest becomes a repeat customer across app and website, with two purchases of one SKU seven days apart | First order uses the curated list, the next interval-based suggestion falls around seven days after the latest purchase, and the customer counts once in an eligible cohort. Retries and fully returned orders cannot inflate the result. |
| AT-15 · ADM-01, ADM-02, ADM-05 | Update a SKU price or fee-eligibility flag after a sale, then open the old invoice and close the shift with a cash discrepancy | The old invoice retains its original values. New carts use the new terms. The manager sees the actual cash difference and the rider responsible for handover. |
| AT-16 · CUS-04, VEN-02, ADM-05, PAY-02 | Buy ₹120 from ODE, ₹50 from shop A and ₹40 from shop B, all fee-eligible, for immediate delivery | ₹210 of goods plus one ₹5 fee gives ₹215 payable. Three seller bills are accessible under one order. Each seller sees only its own lines. Settlement reconciles to ₹215, and this purchase counts as one order for retention. |

**PAY-01, PAY-02 and SEC-01.** Verify prices, permissions, stock, provider signatures, delivery proof and financial state transitions on the backend. Protect privileged accounts with MFA and use encrypted connections. Keep secrets on the server and out of source control and logs. Rate-limit OTP operations. Record actor, reason, time and order for sensitive changes. Retain only the contact and address fields required for the task. Test retries, interrupted connections, duplicate events and concurrent claims with synthetic orders and provider sandbox transactions before real sales.

**Operational readiness.** Exercise a full direct vendor trip and a consolidated trip on the customer app, website and rider's actual login. Verify Gujarati and Hindi rendering, tappable controls, readable prices and recovery on a weak mobile connection. Demonstrate a backup restore, monitor stalled orders/payments and make a rollback available. The earlier engineering targets of p95 ≤500 ms for common reads at 100 concurrent pilot sessions, daily backups and 99.9% monthly availability are planning targets. Record observed results before making a service commitment.

## 10. Working interpretations, dependencies and open decisions

| Subject | Status for the pilot |
|---|---|
| Price and routing details · D01/D03 | The ₹10 tier starts at exactly ₹99. Working interpretations are fee eligibility after allocated merchandise discounts ; direct routing now depends on a single eligible partner seller. The owner supplies the actual excluded SKUs and first-order recommendations. |
| Sellers, billing and settlement · D01/D02 | Each partner sells and invoices its own items. ODE sells and invoices its own stock. Agree who invoices the delivery fee, funds each kind of refund, and receives settlement for each payment method. Verify applicable registrations, seller disclosures, tax treatment and any cross-seller wallet arrangement before live transactions. |
| Rider and customer distribution · D05/D07 | Confirm customer Android distribution, supported devices and app availability alongside the website. Obtain a separate rider-app estimate with one-time and ongoing costs identified. The ₹2,000 ceiling applies only to the optional private rider app. |
| Coverage and capacity · D03/D10 | The manager identifies the first household, activates areas, and sets the capacity and vendor-response escalation time. Whole-village coverage in 2–3 days is an operating target. Decide whether customers may book a future window while the operation is closed. |
| Returns and restrictions · D04/D08 | Set the category-specific return windows, approval limits, cash refund procedure, review thresholds for repeated customer-fault incidents and any reinstatement period. The replacement fee for otherwise-free orders on a restricted account is intentionally open. |
| Technical and commercial setup · D05/D06/D08 | Select an OTP service, a provider supporting mixed-seller UPI collection and verifiable doorstep payments, a notification channel and hosting. Confirm partner settlement terms, data retention and recovery objectives. A modular monolith was proposed for the shared backend. Technology selection belongs in system design. |
| Measuring success · D10 | Repeat purchase is the agreed outcome. Confirm the 30-day reporting window and set a decision threshold after the first cohort can be observed. |
