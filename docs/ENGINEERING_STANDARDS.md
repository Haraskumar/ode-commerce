# Engineering standards — proposed
## Design principles
Modular boundaries before implementation. Prefer a modular monolith unless approved ADR says otherwise. Keep domain rules independent of presentation and persistence where practical. Avoid microservices, queues, caches and patterns without a measured need. Define contracts and dependencies; avoid circular dependencies and shared mutable state. One responsibility per cohesive module, not one file per trivial statement. Use meaningful names and consistent language conventions. Type public contracts and validate runtime inputs. OOP is a tool, not a requirement for every function.

## Review checklist
- Scope matches approved issue and requirement IDs; no unnecessary code or dependency.
- Code is readable, typed, formatted, testable; error handling is explicit; business rules are centralized.
- Access checks include role + resource scope + field filtering. Test different users of same role. No privilege escalation or leakage via lists, search, exports, logs or caches.
- DB constraints and transactional invariants protect stock, money and order states even under retries/concurrency. Monetary values are exact; timestamps/timezone semantics documented.
- Tests cover acceptance criteria, failures, edge cases and regression; real integration tests for relevant boundaries; no skipped failing tests.
- Migrations reviewed, tested and recoverable; observability and documentation updated. No real secrets/PII in code or history.

## Design artifacts required before dependent code
Approved PRD scope; ADR for stack and deployment; architecture diagram, module boundaries, data flows; ERD and data dictionary; state transition rules; API contract and error conventions; permission matrix including field-level scopes; threat model; acceptance/test plan; UX flows; deployment cost and recovery plan. Iterate by module; update approved docs through review rather than freezing all detail forever.

## CI/release
Once stack is approved, add CI for reproducible install, lint, format checks, type checks, tests, build, secret/dependency scanning, and migration tests when applicable. PR requires passing relevant checks and human diff review. Critical security defects block release. Use tagged releases and staging smoke tests; verify backup restore, rollback and alerting. No production credentials for agents. OWASP ASVS is a useful security verification reference, not a certification claim.
