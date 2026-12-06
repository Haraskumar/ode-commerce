# Agent prompts
## G0-01: read-only baseline review
Read AGENTS.md and all docs. Inspect workspace root, Git status and tooling using safe read-only commands. Do not modify anything, install, commit, push, start external services or deploy. Report rule files discovered, missing/contradictory requirements, open decisions, security risks, proposed G0 steps and explicit blockers. Do not select stack or write app code. Wait for owner approval.

## Implementation (after approval)
Work on issue [ID] only. Read AGENTS.md and relevant design. Confirm branch and scope. Propose file-level plan and acceptance tests, security invariants, migration/rollback before edits. Wait for approval. Implement within approved scope, run relevant checks, update docs and report evidence. No commit/push/merge unless specifically authorized.

## Review only
Review the diff for [ID] against approved requirements and AGENTS.md. Do not edit. Prioritize concrete defects in authorization, privacy, state transitions, stock, money, retries, tests and maintainability. Give severity, file/line, evidence, reproduction and suggested fix. Distinguish findings from uncertainty. Report untested areas. Do not approve production deployment.
