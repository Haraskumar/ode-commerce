> **Prototype Overview (FFE–TiE Phase 3 Evaluation):** A working local-first **Django 5.2 + PostgreSQL 17** prototype with four role-based interfaces (**Customer, Retailer, Delivery Partner, Manager**) in **English, हिन्दी, and ગુજરાતી**, running on synthetic data only (not yet hosted on an open public URL).
> Implemented and tested workflows include checkout with duplicate-order protection, staff **MFA** and strict role isolation, shortage holds, owner-gated intake pause/resume, delivery proof kept distinct from **COD cash reconciliation**, backup/restore drills, and automated browser & API smoke tests.
> Built with disciplined AI-assisted engineering (**Astra's top model** for implementation and **Helium Extra High** for independent testing/review), with product requirements, architecture decisions, and verification owned directly — see [PRD](docs/PRD.md), [Decisions](docs/DECISIONS.md), [Security](docs/SECURITY.md), and [Progress](docs/PROGRESS.md).

---

# ODE Commerce (working title)

ODE Commerce is a planned doorstep delivery service for households in one configured Gujarat pilot area: Bayad (Aravalli) or Ode (Anand). Customers will be able to order daily essentials from ODE’s godown and local partner shops through a mobile app or website, in Gujarati, Hindi or English. The main pilot question is whether customers come back for a second order.

**Current stage — synthetic backend slice.** M1 checkout runs locally against a disposable PostgreSQL 17 cluster. The customer app technology, production hosting, later workflows and live integrations remain open.

For persistent synthetic owner setup, follow the [Windows N1A runbook](docs/LOCAL_OWNER.md). It uses a separate local database, site UUID and MFA console, not the disposable customer or workforce servers.

## How an order works

A customer places one order with one checkout and one delivery fee. ODE sells and bills for its own stock. Each partner shop sells and bills for its own items. The customer can find all seller bills on the same order page.

For one eligible partner shop, a rider can collect all prepared items and quantities together and deliver directly. Multi-seller baskets require godown consolidation and are not enabled in this checkout. Customers see the possible partner preparation delay before paying.

## Where to start

| If you need to… | Read |
|---|---|
| Understand pilot scope, business rules and acceptance cases | [Product requirements](docs/PRD.md) |
| Check whether a choice is approved, proposed or open | [Decision register](docs/DECISIONS.md) |
| Start a task with Codex, Cline or Copilot | [Repository instructions](AGENTS.md) |
| Write or review a change | [Engineering standards](docs/ENGINEERING_STANDARDS.md), [security requirements](docs/SECURITY.md) and [testing strategy](docs/TESTING.md) |
| Find the next milestone, available tasks or current progress | [Roadmap](docs/ROADMAP.md), [backlog](docs/BACKLOG.md) and [progress](docs/PROGRESS.md) |
| Find example prompts for a coding assistant | [Prompt examples](docs/PROMPTS.md) |

Use the repository PRD for the current product baseline. If a decision record conflicts with it, identify the affected requirement and check the latest explicit owner decision before implementing that part. Record approved changes in the relevant documents so a new contributor can work from the repository alone.

## Working in this repository

Start with an owner-requested task or an approved issue. Inspect the current branch and changes, keep the diff within scope, run checks appropriate to the change and update affected documentation. The owner reviews the diff and authorizes merges and releases. Deployment also requires the applicable release checks to pass.

Use synthetic customer data for development and testing. Keep credentials and real customer records out of the repository. The root agent instructions define the approval boundaries for dependencies, sensitive changes and Git operations.

## Run the synthetic M1 checkout on Windows

Use 64-bit CPython 3.14 (tested: **3.14.7**), PowerShell, curl and tar. From the repository root:

```powershell
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\scripts\setup-m1.ps1
.\.venv\Scripts\python.exe -m m1.sandbox test
.\.venv\Scripts\python.exe -m m1.sandbox demo
```

Setup installs hash-pinned Python wheels into the project venv and extracts the SHA-256-pinned EDB Windows binary distribution under ignored `.tmp/m1-tools`; no Windows service, system PostgreSQL installation or administrator step is needed. The process-scoped execution policy above does not change machine settings. Exact versions: Django **5.2.20**, Psycopg + binary driver **3.3.9**, PostgreSQL **17.12** (EDB Windows build **17.12-3**). Transitive pins and wheel hashes: [requirements-m1.lock](requirements-m1.lock).

Each run initializes a **new** data directory under `.tmp/m1-clusters`, a random loopback port and per-run SCRAM credentials. The runner applies the Django migration twice, uses a restricted checkout login, stops PostgreSQL and prints the stopped directory. No database URL or existing cluster is accepted by the runner. Stopped synthetic data directories are retained locally for inspection; remove only a specific stopped disposable directory when no longer needed. Schema rollback for this local fixture is a new empty cluster, not reversing real financial writes.

The demo seeds synthetic stock, requests a fictional phone challenge, reads the code privately from the local mailbox and verifies it. Its in-process session then browses, creates an owned cart, gets a quote and submits COD checkout. Submit (201) and lost-response retry (200) show the same reference and ₹130 due. It verifies one purchase, held unit, reservation and slot booking, reads the owned order, logs out and confirms access is denied (401). No code or session credential is printed. Run just these regressions with `.\.venv\Scripts\python.exe -m m1.sandbox test --match m1.test_identity`. See the [login boundary](docs/API_SPEC.md#disposable-customer-login-and-session-lifecycle): no live SMS, public login, production credentials or real payment. The separate local web transport is described below; native transport and production recovery remain open.

For an isolated shift that survives restart, use the [persistent synthetic rehearsal](docs/LOCAL_OWNER.md#readiness-03--persistent-rehearsal). This is a separate profile, not an upgrade to the owner database. For Waitress, the loopback TLS proxy, the separate fail-closed staging profile and a later phone exercise, see [Readiness 04](docs/PRIVATE_STAGING.md). The [full verification command](docs/TESTING.md#readiness-04-local-gate) also requires the hash-pinned server wheel.

## Local workforce authentication

After [setup](#run-the-synthetic-m1-checkout-on-windows) (including the approved PyOTP pin), run `.\.venv\Scripts\python.exe -m m1.sandbox workforce`. It starts two local HTTPS listeners on one **new, disposable** PostgreSQL cluster:

- **Operators:** [https://127.0.0.1:8765/](https://127.0.0.1:8765/) — activate or sign in; shop products/orders, manager assignment and exceptions, rider deliveries and cash. English, Gujarati or Hindi.
- **Customer:** [https://localhost:8766/](https://localhost:8766/) — separate fictional checkout and proof. Use distinct browser profiles for each account. Confirm the local certificate fingerprint shown in the terminal before granting a local exception. Do not expose either server on the network.

No default accounts. Follow [owner bootstrap](docs/SECURITY.md#bootstrap-and-operation) in the private terminal. Create each login, grant `vendor` for the corresponding seller or `manager` / `rider` for the printed site, then activate in the operator browser. Use a time-based authenticator and wait for a fresh code between privileged actions. Each vendor reports stock in **Products** before customer browsing. Choose **Partner shops** in the customer demo. Keep Shop orders and My deliveries open; refresh at handoffs. Acknowledging an assignment does not confirm pickup. The [staffed fallback](docs/OPERATIONS.md#staffed-queue-watch) still applies. Use the terminal for setup, access changes and `quit`.

For the [combined local release checks](docs/TESTING.md#readiness-04-local-gate), run `.\.venv\Scripts\python.exe -m m1.verify` after setup. The smoke runners probe fresh loopback HTTPS ports, not the interactive defaults. For a focused rehearsal use `-m m1.sandbox operator-smoke` (separate Chrome contexts, three completed purchases and one cancellation) or `-m m1.sandbox workforce-smoke` (HTTPS API isolation). The operator driver prints the path to synthetic screenshots under `.tmp/ui-review-*`. No live SMS, workforce recovery release or production deployment.

## Local staff delivery and cash demo

After setup, run `.\.venv\Scripts\python.exe -m m1.sandbox delivery-demo`. It logs in a fictional customer, checks out and packs an own-stock order, transfers custody between assigned riders, records cash, fails proof, then reattempts and reconciles a short manager handover. Expected: 13000 paise collected, 12000 received, 1000 still held. Staff are in-process fixtures, not browser logins. See the [delivery contract](docs/API_SPEC.md#m3-packed-godown-order-to-rider-cash-reconciliation).

## Local customer browser demo (fictional data only)

From the repository root, with 64-bit Python 3.14 and OpenSSL available (the runner also checks Git for Windows' bundled OpenSSL):

```powershell
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File .\scripts\setup-m1.ps1
.\.venv\Scripts\python.exe -m m1.sandbox browser
```

Open **https://127.0.0.1:8765/** on the same computer. Each run creates a fresh loopback database and a one-day self-signed TLS certificate; it installs no trusted CA. If your browser warns, compare the certificate's SHA-256 fingerprint with this run's console output before accepting a local exception for this origin. Do not disable certificate checks globally. If browser policy prohibits an exception, use the automated smoke command instead. Only one demo can use port 8765 at a time.

Choose a language, request the fictional code and verify it. Add packs from one seller, then open **Cart**. Use the quantity buttons or tap the number to enter a count. Select a saved address or enter fictional delivery details. Review the seller, delivery fee, cash due and estimate before placing the order. The partner fixture is ₹75 goods + ₹20 delivery and awaits shop acceptance. If checkout loses its reply, use **Recover submitted order** in that tab before shopping again. On a clean profile, verify the same fictional customer and open **My orders** to find the order or look up a full reference. Refresh if necessary; a missing entry is not proof that submission failed. Do not place another order to test it. This browser has no shop or rider login. Run the same runner with `two-vendor-smoke` to follow each purchase through its own shop, the shared rider, proof and cash close. Operator identities remain confined to a separate local process. No SMS is sent or money collected. Press Ctrl+C to stop. See [pilot gaps, exception handling and the restore drill](docs/OPERATIONS.md).

```powershell
# Each command owns and stops its cluster.
.\.venv\Scripts\python.exe -m m1.sandbox test --match m1.test_web
.\.venv\Scripts\python.exe -m m1.sandbox test
.\.venv\Scripts\python.exe -m m1.sandbox browser-smoke
```

The optional smoke driver uses installed Node (tested with v24) and desktop Chrome or Edge headless, an isolated temporary profile and a trust exception pinned to this run's ephemeral public key. The browser uses real HTTPS and cookies; the Django client tests separately exercise denied cases. Do not expose this demo on a LAN or reuse its certificate, clock, fixed number, mailbox display or settings for production. See the [local browser contract](docs/API_SPEC.md#local-browser-transport).
