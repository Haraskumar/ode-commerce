# N1A · local owner setup (Windows PowerShell)

Synthetic development only. No HTTP server, customer login, live transactions or remote database. For the automated two-cluster proof, after [the pinned setup](../README.md#run-the-synthetic-m1-checkout-on-windows) run **`.\.venv\Scripts\python.exe -m m1.test_local_owner`**. It does not use your persistent directory. Use a private terminal without transcription for the steps below.

## Dedicated database

From the repository root in a fresh shell (no `PG*`, `DJANGO_SETTINGS_MODULE`, sandbox or workforce variables). Use an unused loopback port. Keep the ignored `.ode-local` directory private and separate from disposable clusters. Stop on any error.

```powershell
$pg = Resolve-Path .\.tmp\m1-tools\pgsql\bin
$py = Resolve-Path .\.venv\Scripts\python.exe
$data = "$PWD\.ode-local\data"
$env:ODE_LOCAL_MODE = 'synthetic-owner'
$env:ODE_LOCAL_SITE = '00000000-0000-0000-0000-000000000001' # Bayad example

# First time ONLY. -W prompts privately for the new local administrator password.
if (Test-Path $data) { throw 'Existing cluster: skip initialization' }
& "$pg\initdb.exe" -D $data -U ode_local_admin -A scram-sha-256 -W --locale=C --encoding=UTF8
if ($LASTEXITCODE) { throw 'Initialization failed' }

# Start only when stopped. Do not run initdb again.
& "$pg\pg_ctl.exe" -D $data -w -l "$PWD\.ode-local\server.log" -o "-h 127.0.0.1 -p 55439" start
if ($LASTEXITCODE) { throw 'Start failed' }
& $py -m m1.local_owner migrate
if ($LASTEXITCODE) { throw 'Migration failed' }
& $py -m m1.local_owner console
```

`migrate` checks the dedicated directory, creates `ode_owner_local` and roles if needed, applies migrations and grants. It prompts for the admin password and, **only at first role creation**, a separate random provisioning password (32+ characters). It does not reset credentials. Checkout and operator roles have no login. The console needs only the provisioning password and two distinct retained secrets: a Django secret and factor encryption key, each 32 random bytes encoded as 64 hex digits. Generate once in a private password manager. Never paste secrets into commands, logs or files here. The console reads the port from the dedicated cluster, not from a supplied connection string.

## Private console

The site UUID is selected **before** it exists. For your own fictional IDs generate each once with `[guid]::NewGuid()` and retain it. These commands use the proof's example IDs. Supply a different random 43+ character URL-safe invitation at each hidden bootstrap/create prompt. Enrol within 30 minutes using that invitation, a new 15–128 character password, and a **new independent random 32-character Base32 key** (A–Z, 2–7, no padding) configured privately in your authenticator (SHA-1, six digits, 30 seconds). Enter the setup key and current code at hidden prompts. No key or QR is printed. A failed confirmation rolls back activation. After enrolment, each owner command requires login, password and a fresh code; wait for the next step even after a rejected operation. Existing attempt budgets and recovery holds apply.

```text
bootstrap owner
enrol owner
area "Bayad, Aravalli, Gujarat" "Test godown" on
slot 2026-12-08 6
shop 00000000-0000-0000-0000-000000000003 "Shop A" 12 4 on
shop 00000000-0000-0000-0000-000000000004 "Shop B" 12 4 on
create alpha
grant alpha vendor 00000000-0000-0000-0000-000000000003
enrol alpha
create bravo
grant bravo vendor 00000000-0000-0000-0000-000000000004
create manager
grant manager manager 00000000-0000-0000-0000-000000000001
create rider
grant rider rider 00000000-0000-0000-0000-000000000001
sku 00000000-0000-0000-0000-000000000006 "Test soap" "100 g" off
offer 00000000-0000-0000-0000-000000000003 00000000-0000-0000-0000-000000000006 7500 12000 on on
offer 00000000-0000-0000-0000-000000000004 00000000-0000-0000-0000-000000000006 11000 12000 on on
show
stock <offer-id-from-show> 2
show
quit
```

- Enrol each remaining fictional account with `enrol LOGIN` after its grants. Use `status LOGIN`, not another create, for existing accounts. `reinvite` is for never-confirmed non-owners only. `revoke LOGIN ROLE UUID`, `suspend LOGIN` and `hold-factor` / `hold-password LOGIN` retain the workforce rules; there is no release command. Account suspension/holds are global; site-scoped grants do not imply zone-wide access.
- The sample date matches the test clock. Substitute the intended IST date for another run. `slot DATE CAPACITY` covers 06:00–22:00; it cannot erase bookings. `area` controls zone activity and the godown label; site, locality and parent IDs are fixed. `shop` takes a seller UUID, label, preparation minutes, response minutes and active switch. A seller cannot move between sites. Repeat those commands, `grant`, `sku` and `offer` with the same IDs; check `show` for stable IDs, prices, grants, booked capacity and balances. Audit events record repeated writes.
- `sku` ends in requires-expiry; `offer` ends in selling paise, MRP paise, fee eligibility, listing. Change just the last switch to `off` to unlist. Prices are positive integers, no rounding, selling price ≤ MRP. Product identity is never updated through an offer.
- **Do not include stock in a setup replay.** Replace the placeholder with the offer UUID. `stock` sets the [absolute cumulative verified ceiling](DATABASE_SCHEMA.md#n1a-local-owner-setup-and-verified-units), not free packs or a delivery adjustment. Check `ceiling − free` for commitments including delivered units. Null means unverified. The vendor report remains separate and zero blocks sale. Only the isolated proof exercises customer and vendor HTTP requests; the persistent console does not accept orders.

To select Ode in the same cluster after quitting, keep the same secrets, run the following, then enter `area "Ode, Anand, Gujarat" "Other godown" on`, `shop 00000000-0000-0000-0000-000000000005 "Shop C" 20 5 on`, its slot and seller-specific offer. Use the existing SKU UUID; check `show`. Changing selection does not move shops, revoke grants or disable another site's records.

```powershell
$env:ODE_LOCAL_SITE = '00000000-0000-0000-0000-000000000002'
& $py -m m1.local_owner console
# After quit, stop this dedicated cluster only.
& "$pg\pg_ctl.exe" -D $data -m fast -w stop
```

## Continuation contract

Future CSV callers: [provision.run](../m1/provision.py) takes `(owner_login, password, fresh_code, command_tuple)` on the configured console. Typed rows: `("sku", sku_uuid, label, pack, requires_expiry_bool)` and `("offer", seller_uuid, sku_uuid, unit_paise_int, mrp_paise_int, eligible_bool, listed_bool)`. UUIDs are Python UUID objects. Each returns a dictionary with `id` and the saved fields. A mismatched SKU raises `sku_conflict`; offers upsert by seller and SKU. No stock, implicit grants, human-label matching or credential columns. A future batch must define its own bounded transaction, validation and proof semantics; do not loop with one replayed code. CSV is **not** implemented.

[0024](../m1/migrations/0024_owner_setup.sql) adds a private schema, audit and guarded functions, no data rewrite or default accounts. On failure keep the data and keys, resolve the cause and rerun `migrate`. For rollback stop the console and leave the additive schema intact; restore a separately verified stopped development backup with its matching keys if needed. Do not reverse order history, reset an existing cluster or use a fresh key to work around a lost factor.
