# Readiness 04 · local candidate, not authorization to connect phones

**No public listener.** All workers, the TLS proxy and the test database bind only to IPv4 loopback. No host, external OTP provider, DNS, certificate distribution, schedule, recovery objective or phone access has been approved. D03b, D05 and D08 remain open. Do not feed this profile real identities, addresses, orders or money.

## Choose the boundary

| Profile | Data and identity | Entry |
|---|---|---|
| Disposable demo | New test cluster; fixed synthetic browser identity. Not a staging fallback. | Existing sandbox demos only. |
| Persistent rehearsal | One marked synthetic shift; separate worker credentials, supervisor-only private test pipe. | [Initialize and provision a **new** shift](LOCAL_OWNER.md#readiness-03--persistent-rehearsal); replace `start` with `stack` below. |
| Private staging | Dedicated pre-provisioned database, independent keys, real clock. Workforce MFA; **no customer verification adapter**. | Per-worker preflight and isolated startup below. Customer readiness is deliberately red. |

After [Windows setup](../README.md#run-the-synthetic-m1-checkout-on-windows), install the reviewed server wheel **only in the project venv**, then use a private terminal:

```powershell
$py = Resolve-Path .\.venv\Scripts\python.exe
& $py -m pip install --only-binary=:all: --require-hashes -r requirements-private.lock
$site = [guid]::NewGuid()
& $py -m m1.rehearsal init $site
$shift = Read-Host 'New rehearsal ID, not site ID'
& $py -m m1.rehearsal console $shift
& $py -m m1.rehearsal stack $shift
```

Retain the selected **site** UUID before init (use a variable for it), the returned shift ID and external key separately. Configure one area, two shops and the staff grants before starting. Use `status` (both /live and /ready), `owner`, `restart` and `stop`. The TLS certificate rotates on each synthetic startup. Use the [automated stack test](../m1/test_stack.py) for isolated certificate trust; never disable TLS checks. The test delivery pipe does not exist in staging. The [full gate](TESTING.md#readiness-04-local-gate) needs no pre-existing shift.

## Private worker contract

For a future **authorized, isolated synthetic** installation only. No staging initializer is run by a web process. A migration operator must independently prepare PostgreSQL 17 on loopback: empty dedicated `ode_private`, schema migrated through the checkout's actual leaf, roles `ode_checkout` and `ode_operator` with separate SCRAM logins and **no memberships**, separate `ode_provision`, no public CONNECT, explicit CONNECT only for intended roles. Use [rehearsal_grants](../m1/db_grants.py) for the split worker grants and the [marker definition](../m1/rehearsal_setup.py) for `ode_shift.marker` with the independently recorded instance and site UUIDs. Only the migration operator owns schema objects. Provision precisely one site under owner control. The [scratch fixture](../m1/private_drill.py) shows the prerequisites; it is **not** an upgrade or provisioning command for another database. Never repoint a rehearsal or owner cluster. No schema downgrade or migration is required by this delta.

Use a clean process without PG*, DATABASE_URL, ODE_* or DJANGO_* overrides. Render a [worker file](templates/private-worker.example.json) per role outside the checkout, readable only by that worker. Replace numeric placeholders with JSON integers (distinct unprivileged ports, not 8765/8766). Customer uses `ode_checkout` and **omits** factorActive/factorKeys. Use independent random guard, Django and DB secrets per role. Both see the same delivery-only secret and staging address ring; retain old decryption IDs. Only staff sees the factor ring. Use lower-case hex keys. Do not reuse synthetic keys or names across environments. Record key IDs and verify escrow separately; structural checks cannot prove a never-used key is the intended one. Keep the [edge file](templates/private-edge.example.json) separate: matching origins, upstream ports and guards only, plus actual TLS paths. Certificate SANs must cover both names. No configuration in the page, arguments, Git or logs.

One command per isolated environment, with `PRIVATE_CONFIG` injected as an absolute file path and `PORTAL` set to staff or customer:

```sh
python -m m1.private preflight "$PORTAL"
```

0 = worker checks passed; 1 = refused, investigate environment, key rings, database/marker, role and exact migration history; 2 = configuration validated but **customer identity unavailable**. Both workers must pass before a shift. No flag enables real or test OTP in private staging. Customer /live remains diagnostic; /ready and / return 503; challenge and verification cannot create sessions. No customer shift until a separately approved provider, sender/consent, sandbox delivery/retry/recovery evidence and compatible client are integrated. No on-start seeding or migration.

The following is a **Linux command template**, not evidence of Linux installation. Use independently reviewed platform wheels for the existing lock, Node 24, OpenSSL 3 with CMS GCM, PostgreSQL 17 tools, and separate unprivileged principals. Run one foreground process per terminal, stdin held open. Validate the edge with the single-line JSON on stdin (a secret manager can render it compactly).

```sh
node scripts/private-edge.mjs --check < "$EDGE_CONFIG"
python -m m1.private serve "$PORTAL"
{ cat "$EDGE_CONFIG"; printf '\n'; cat; } | node scripts/private-edge.mjs
curl --fail --cacert "$CA_FILE" --resolve "$HOST:$PORT:127.0.0.1" "https://$HOST:$PORT/live"
curl --fail --cacert "$CA_FILE" --resolve "$HOST:$PORT:127.0.0.1" "https://$HOST:$PORT/ready"
```

The edge reads one JSON line; use a file without a trailing newline for the pipeline above. Validate both hosts and the issuing chain separately. Check certificates and exact Host **and** Origin, not just different ports. The proxy allowlists headers and overwrites the transport assertion, never forwards arbitrary destinations or raw forwarding headers. Waitress requires the per-role secret and loopback peer before accepting HTTPS; the guard is not a user login. Protect the host and local sockets. No remote proxy trust. Upstream deadline 10 s; a 502/504 never proves rollback. Django deployment checks run at startup. Only security.W005 and W021 are accepted: one-hour host-only HSTS, no control over all descendants or public preload registration. Other issues fail preflight.

To drain, stop admissions via owner MFA if possible, press Enter on the edge, wait for active responses, then Enter on each worker. Preserve server evidence and check outstanding physical steps before restart. Roll back with the last reviewed application, matching settings, worker grants and retained keys **only if compatible**; otherwise keep isolated. Do not switch to a demo, reverse financial history, restore over a writable target or infer that stopping the edge recorded a pause.

## Phone card — after separate authorization only

1. Require an approved private network path and access list, private name resolution and trusted matching certificates on every device; today's loopback edge cannot serve a phone. Verify time, correct host, TLS and both readiness checks. Record site, shift, named owner and duty manager, reference-only evidence and the staffed fallback. Use only fictional goods, people and cash.
2. Owner privately provisions individual invitations with expiry, fresh passwords and independent authenticators; grant the manager and one rider only their site, and each vendor only its seller. No shared MFA or owner browser. Use separate profiles/devices for customer at `https://customer.example.invalid:9443`, vendor, rider and manager at `https://staff.example.invalid:9444`; another isolated profile for shop B. Confirm B cannot see or act on A's order. Use the approved customer channel only.
3. Confirm physical ceilings and vendor reports. Buy two ₹40 rice packs and ₹30 dal from A, one ₹10 fee. Interrupt connectivity at submit; background/resume, recover the exact intent or check verified history. No second checkout to probe success. Pause via owner MFA, refresh manager Board; new admission fails, committed replay and existing tasks continue.
4. Reassign a separate test task to a separately authorized relief rider **before release**; verify former access vanishes. On a different order report a shortage: queue and detail show the hold, no readiness/receipt prompt, review is not clearance. Do not dispatch or invent consent. Test weak connectivity at release, receipt and cash, with explicit refresh. Follow [physical uncertainty rules](OPERATIONS.md#uncertain-physical-actions). Test a failed attempt without losing custody or charging again.
5. Check proof independently of cash. Match rider-held cash, physical receipts and Daily COD opening + collections − acknowledgements = closing. Record a short handover as actually received, leave the difference open. Contact duty owner for discrepancies. Only owner resumes with observed version, fresh MFA and reason. If Board is inaccessible use the separate owner console where available; if unavailable stop the exercise, restrict ingress, notify staff through the agreed fallback and reconcile after recovery. Never treat an outage as a pause or grant manager override.
6. Sign out, revoke rehearsal grants, review retained device data and stop access. Record device/OS, network, lock/unlock, background and reconnect outcomes in each language. Physical phones, locked-screen delivery and human Gujarati/Hindi/English review remain unobserved; foreground checks are not notifications.
