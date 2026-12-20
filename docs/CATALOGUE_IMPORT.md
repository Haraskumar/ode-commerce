# Business Owner Catalogue & Inventory Guide (N1B, Local)

Plain-language Windows PowerShell runbook for managing a permanent, multilingual (`en`/`gu`/`hi`), seller-specific product catalogue using the private owner console (`m1.local_owner` / `m1.catalogue_import`). **Synthetic local database only** — no live orders, web uploads, or cloud deployment yet.

---

## 1. Sample CSV Template

Repository template (11 fictional grocery items including **two pack sizes** of Basmati Rice, Gujarati/Hindi names, aliases, and exact INR prices):

- [docs/templates/catalogue-sample.csv](templates/catalogue-sample.csv) (saved as UTF-8 with BOM so Microsoft Excel and LibreOffice Calc open Gujarati and Hindi cleanly).

**Required columns (14) + optional column (1):**

| Column | Required | Accepted Format / Notes |
|---|---|---|
| `sku_code` | Yes | 2–64 ASCII letters/digits/`.`/`_`/`-`, starting with letter/digit (e.g. `BASMATI-RICE-1KG`). Immutable once created. Normalized uppercase; case-insensitive unique. |
| `name_en` | Yes | English name, 1–128 chars. |
| `name_gu` | Blank OK | Gujarati name (`બાસમતી ચોખા`). Falls back to `name_en` if blank. |
| `name_hi` | Blank OK | Hindi name (`बासमती चावल`). Falls back to `name_en` if blank. |
| `brand` | Blank OK | Brand label, ≤128 chars. |
| `category` | Blank OK | Category label, ≤128 chars (e.g. `Grains`, `Personal Care`). |
| `aliases` | Blank OK | Search aliases separated by `\|`, e.g. `chokha\|rice\|basmati` (max 20, ≤64 chars each). |
| `pack` | Yes | Pack size (`1 kg`, `500 g`, `1 L`). Immutable per `sku_code` — use a new `sku_code` for a different pack size! |
| `variant` | Blank OK | Variant (`Regular`, `Neem`, `Mint`). Immutable per `sku_code`. |
| `requires_expiry` | Yes | Exactly `true` or `false`. Immutable per `sku_code`. |
| `selling_price_inr` | Yes | **Exact INR rupees**, e.g. `40`, `99.5`, `99.50`, `120.00`. Must be `> 0` and `<= mrp_inr`. Converted to integer paise internally (never floating point). Rejects `₹`, commas, negative numbers, `0`, scientific notation (`1e2`), and >2 decimals (`40.125`). |
| `mrp_inr` | Yes | Same exact INR format as `selling_price_inr`. Must be `>= selling_price_inr`. |
| `fee_eligible` | Yes | `true` (counts toward free-delivery threshold) or `false`. |
| `listed` | Yes | `true` (visible to customers when in stock) or `false` (hidden/unlisted). |
| `initial_verified_stock` | Optional | Blank or whole number `>= 0`. **Create-only:** applied only if that offer has **no** verified stock record yet. Repeat imports **never** reset or replenish existing stock! |

**Limits:** max **2 MiB** file size, max **1,000** product rows, UTF-8 / UTF-8-BOM only, no formulas starting with `=` or `@`, no deletions by omission.

---

## 2. How Inventory Works (No Manual Sales Math Required)

The database keeps **two separate** numbers for every partner-shop offer:

1. **Owner-verified cumulative ceiling** (`partner_verified_stock.units`, shown as `ceiling` in `show`).
2. **Vendor-reported indicative availability** (`vendor_availability_event`, shown as `provisional` in `show`; vendors update this in the **Products** screen; `0` blocks ordering immediately).

**What `committed` means:** Under `0020_shop_manifests.sql`, `committed` counts **all accepted, non-cancelled units** — both **accepted orders awaiting delivery** (`accepted_open`) **and** **completed deliveries** (`delivered`). So:

> `free_to_sell = ceiling - committed`  (`committed = accepted_open + delivered`)

**Business example (`100` initial, `20` delivered, `50` newly received):**

| Step | Command | `ceiling` | `committed` (`delivered`) | `free` (sellable) |
|---|---|---:|---:|---:|
| Initial stock load | CSV `initial_verified_stock=100` (or `stock <offer> 100`) | `100` | `0` (`0`) | **`100`** |
| 20 units delivered | *(customer order + vendor accept + delivery proof)* | `100` | `20` (`20`) | **`80`** |
| Price update or CSV re-import | `offer-code` or `--apply` CSV (even with `initial_verified_stock=100`) | `100` | `20` (`20`) | **`80`** *(unchanged!)* |
| **50 new packs arrive** | **`stock-add <offer> 50 REC-2026-001`** | **`150`** | `20` (`20`) | **`130`** |
| *Alternative: physically counted 130 unallocated packs* | **`stock-free <offer> 130 100 20 [REC-FREE-001]`** *(after reading `observed: {ceiling: 100, committed: 20}` from `show`)* | **`150`** | `20` (`20`) | **`130`** |

- Use **`stock-add <offer> <delta> <ref>`** when receiving a delivery (e.g. `REC-2026-001`, `+50`) or removing damaged packs (e.g. `DMG-2026-001`, `-3`). Requires a stable caller-supplied receipt reference (`ref`, scoped uniquely to `(site_id, lower(ref))`): if a reply is lost, reuse the **same** `ref` with fresh MFA to retrieve the original receipt without applying a second delta or duplicating audit events. Reusing `ref` with a different delta, offer, seller or operation returns `409 receipt_conflict`. Two distinct deliveries with identical quantities must use two distinct `ref` values.
- Use **`stock-free <offer> <unallocated> <expected_ceiling|none> <expected_committed> [ref]`** only for physically counted **unallocated** packs (not packs already set aside for confirmed orders — and remember some accepted packs may already be away from the shop with a rider, so never subtract every open order blindly or alter the cumulative ceiling formula!). Read `observed.ceiling` and `observed.committed` from `show` before counting; if stock changed before submission, `stock-free` returns `409 stale_stock` with the live `current` counts so you can recount safely. Pass an optional `ref` if you want exact lost-reply replay.
- Use **`stock <offer> <ceiling>`** only if you intentionally want the absolute cumulative ceiling.

---

## 3. Step-by-Step Windows PowerShell Workflows

Start the dedicated local cluster first (see [LOCAL_OWNER.md](LOCAL_OWNER.md)):

```powershell
$py = Resolve-Path .\.venv\Scripts\python.exe
$env:ODE_LOCAL_MODE = 'synthetic-owner'
$env:ODE_LOCAL_SITE = '00000000-0000-0000-0000-000000000001' # Bayad example (matches LOCAL_OWNER.md)
$shopA = '00000000-0000-0000-0000-000000000003' # Bayad Shop A
$shopB = '00000000-0000-0000-0000-000000000004' # Bayad Shop B
# For Ode (00000000-0000-0000-0000-000000000002), use Shop C (00000000-0000-0000-0000-000000000005).
```

### A. Create a catalogue & import products (always dry-run first!)
```powershell
# 1. Dry-run (read-only, zero DB writes, does NOT consume an authenticator code):
& $py -m m1.catalogue_import --site $env:ODE_LOCAL_SITE --seller $shopA --file .\docs\templates\catalogue-sample.csv --dry-run

# 2. Apply atomically (ONE owner MFA code for the entire file; all-or-nothing rollback):
& $py -m m1.catalogue_import --site $env:ODE_LOCAL_SITE --seller $shopA --file .\docs\templates\catalogue-sample.csv --apply
```
If you are already inside `& $py -m m1.local_owner console` (`owner>`), use forward slashes:
```text
import 00000000-0000-0000-0000-000000000003 docs/templates/catalogue-sample.csv dry-run
import 00000000-0000-0000-0000-000000000003 docs/templates/catalogue-sample.csv apply
```

### B. Add an existing SKU to a second shop (independent price)
Copy the same rows into Shop B's CSV, keep `sku_code`, `pack`, `variant`, `requires_expiry` and product names **identical**, change `selling_price_inr` / `mrp_inr`, and run `--dry-run` then `--apply` with `--seller $shopB`. Shop A's price and shared product metadata stay untouched. Or inside `owner>`:
```text
offer-code 00000000-0000-0000-0000-000000000004 BASMATI-RICE-1KG 105.00 120.00 on on
```

### C. Update prices for one shop
Edit `selling_price_inr` / `mrp_inr` in that shop's CSV (leave `initial_verified_stock` blank) and run `--dry-run` then `--apply`. Historical orders keep their original prices, and sold inventory is never restored.

### D. Update product metadata / rename (explicit opt-in + reviewed snapshot hash)
Default imports **refuse** to overwrite shared product names, brand, category, or aliases (`master_conflict`). Because one SKU can be shared across shops and sites, `--dry-run --update-master` prints `master_changes` (all `affected_sellers` and `affected_sites`) and a `master_plan_hash`:
```powershell
# 1. Preview affected shops/sites (read-only, zero writes):
& $py -m m1.catalogue_import --site $env:ODE_LOCAL_SITE --seller $shopA --file .\my-updated-names.csv --dry-run --update-master

# 2. Apply with the reviewed master_plan_hash (stale snapshots return 409 stale_master):
& $py -m m1.catalogue_import --site $env:ODE_LOCAL_SITE --seller $shopA --file .\my-updated-names.csv --apply --update-master --expected-master-hash <MASTER_PLAN_HASH>
```
Or inside `owner>`:
```text
sku-meta-preview BASMATI-RICE-1KG "Premium Basmati Rice" "પ્રીમિયમ બાસમતી ચોખા" "प्रीमियम बासमती चावल" "Fictional Mill" "Grains" "chokha|rice|basmati"
sku-meta BASMATI-RICE-1KG "Premium Basmati Rice" "પ્રીમિયમ બાસમતી ચોખા" "प्रीमियम बासमती चावल" "Fictional Mill" "Grains" "chokha|rice|basmati" <APPROVAL_HASH>
```
*(Changing `pack`, `variant`, or `requires_expiry` on an existing `sku_code` is always rejected — create a new `sku_code` instead. Legacy UUID-only SKUs created by `sku <uuid>` have `code = NULL` and are never matched by product name or implicitly assigned a `sku_code`.)*

### E. Unlist a product
Set `listed` to `false` in the shop's CSV and re-import, **or** inside `owner>`:
```text
offer-code 00000000-0000-0000-0000-000000000003 SOAP-100G 35 40 on off
```

### F. Report vendor availability vs replenish owner-verified stock
- **Shopkeeper (Vendor portal → Products):** reports live `indicativeQuantity` (`0` hides/blocks sales immediately).
- **Owner (`owner>` console):**
  - `show` — prints `sku_code`, `offer id`, `ceiling`, `accepted_open`, `delivered`, `committed`, `free`, `observed` (`{ceiling, committed}`), and `provisional`.
  - `stock-add <offer-id> 50 REC-2026-001` — add 50 newly received packs using a stable receipt reference (reuse the exact same `ref` after an uncertain reply).
  - `stock-free <offer-id> 130 150 20 [REC-FREE-001]` — set physically counted **unallocated** packs against the `observed` `(ceiling, committed)` snapshot from `show`. Pass `none` if `ceiling` is null (uninitialized). Rejected with `409 stale_stock` if stock moved since `show`.

### G. Correcting invalid CSV rows
`--dry-run` (and `--apply`) prints JSON with exact `row`, `sku_code`, `field`, and `message` for every bad row. Because `--apply` runs inside **one** atomic transaction, **even a single invalid last row rolls back the entire file** — fix the flagged rows in Excel/Calc, re-save as **CSV UTF-8**, rerun `--dry-run` until `errors` is `[]`, then rerun `--apply` with a fresh authenticator code.

---

## 4. Saving from Excel Without Breaking Gujarati/Hindi
In Microsoft Excel choose **File → Save As → CSV UTF-8 (Comma delimited) (*.csv)**. Do **not** choose the legacy "CSV (Comma delimited)" ANSI option, which turns Gujarati/Hindi characters into `????`. Always confirm with `--dry-run`.
