# Work backlog
| ID | Task | Status | Depends on | Exit evidence |
|---|---|---|---|---|
| G0-01 | Import starter and verify agent instructions | Ready for owner | None | Reviewed files; local baseline commit |
| G0-02 | Review PRD and classify open decisions | Pending | G0-01 | Owner-reviewed requirement list and decision log |
| G1-01 | Propose stack and architecture options | Pending | G0-02 | Approved ADR; cost and tradeoffs |
| G1-02 | Design schema, state machines, API, permissions, threat model and UX | Pending | G1-01 | Approved design and acceptance tests per module |
| G2-01 | Scaffold and CI | Pending | G1-02 relevant approvals | Reproducible build and passing checks |
| G2-02 | Authentication and authorization slice | Pending | G2-01 | Isolation and revocation tests |
See ROADMAP.md for remaining gates. Split tasks into small issues with requirement IDs before execution.
