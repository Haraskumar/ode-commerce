# ADR-0002: Pilot clients and stack shortlist

**Status:** Proposed
**Date:** 2026-12-07

**Context:** An installable customer app and website are mandatory. Rider web is the cost-unknown baseline. The client shortlist remains proposed. [D05a](../DECISIONS.md) separately approves Django, Psycopg and PostgreSQL for the synthetic M1 backend only; no production provider is selected.

**Options and tradeoffs:** Keep PostgreSQL and the same server-side order rules across candidates. The existing ASP.NET Core + React Native alternative remains viable. For the Django API, compare these customer surfaces; staff portals can stay ordinary responsive web screens.

| Customer app | What ships | Main trade-off |
|---|---|---|
| Shared React/TypeScript website + Capacitor Android | The same web UI runs on the website and as bundled assets in an Android WebView, with a native bridge for selected device APIs. | One customer UI to translate and maintain. Still own Android signing, deep links, WebView behaviour, plugin permissions, upgrades and device QA. Keep bridge-specific code outside checkout rules. |
| Trusted Web Activity (TWA) | The Android entry opens the verified hosted website in a supporting browser; Digital Asset Links associate app and origin. It does not bundle the Capacitor UI or supply its plugin bridge. | Lowest UI duplication if browser capabilities suffice. Offline behaviour depends on the web app; validate origin association, browser support and external-payment return. |
| Native Kotlin + separate website | Ship native Android screens calling the same Django API. | Most direct control over Android lifecycle and device integrations; two UI implementations need localization, accessibility and checkout parity testing. |

**Decision:** Proposed shortlist only. Evaluate shared React/TypeScript + Capacitor before committing to a separate Kotlin UI or a browser-backed TWA. No hosting, paid build service, distribution channel or dependency approved. See [Capacitor documentation](https://capacitorjs.com/docs), its [MIT licence](https://github.com/ionic-team/capacitor/blob/main/LICENSE), [React with TypeScript](https://react.dev/learn/typescript) and the [Android TWA overview](https://developer.chrome.com/docs/android/trusted-web-activity/overview).

**Consequences and risks:** Shared UI reduces duplicate screen work, not parity testing. Compare build/sign/update effort, plugin maintenance and device testing, not just initial screen count. Before adoption review supported releases and licences of any plugins. Keep the API and hosted website usable if the Android shell is replaced. The ₹2,000 condition applies only to an optional private rider Android app.

**Smallest decision prototype (planned, not built):** One target low-end Android phone, its browser, one signed test build, one shared screen flow and a synthetic order/status endpoint. Start with the hosted React UI and the same UI packaged by Capacitor; do not build three full apps. Choose Gujarati or Hindi, enter a one-item cart, verify a test identity, switch out to a simulated payment app/link, interrupt connectivity, kill/reopen the app and return to that order. Repeat in the browser; check English and the other script, back navigation, keyboard/tap targets, readable totals, session recovery, install/update and exactly one order after retry. No production OTP, money or payment SDK required; simulated return is not provider verification.

**Validation / rollback:** Record device/OS, screenshots, cold-start and recovery observations, missing native capabilities, plugins/permissions required and developer build/update effort. Prefer the shared shell if it passes on the device with maintainable plugins; if browser-only capabilities suffice, verify installed TWA origin association and return path on that phone. If a required flow fails, prototype only that flow in Kotlin as a comparator. Bring measured results and distribution/cost implications to the owner; retain the website/API regardless of choice.

**Owner approval:** Pending. See the [pilot design](../ARCHITECTURE.md) and [decision register](../DECISIONS.md).
