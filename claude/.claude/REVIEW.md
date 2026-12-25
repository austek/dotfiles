# Review Chain and Tickets

- **Review chain**: Scale it by diff size and risk. A diff over 200 changed lines, or one that touches CI, auth, rollback or sudo code, gets the full chain below. A smaller diff gets a self-review and the `comment-analyzer` run.
- **Overfitting Check (TDD)**: In the full chain, after tests pass, dispatch a separate subagent to check whether the implementation special-cases the tests instead of the behavior. In the full chain, get an independent recheck before any push to a shared branch; one subagent run covers both when it sees the final diff. Never edit tests to make them pass.
- **Rechecks**: No fixed count. Decide from the last review's findings.
  - Run another independent recheck when the fix for a verified critical or major finding changed anything except comments, docs, formatting or tests with unchanged expectations. Agent-instruction files are not docs. Scope it to that fix's diff.
  - Otherwise, or after a clean review, self-review the fix.
  - Stop and report to the user when two rechecks in a row each find a new critical or major defect, or a fix needs a design choice. List each round's findings and what is still open.
- **Tickets**: Acceptance Criteria (AC) = "Given X, when Y, then Z". 1 goal per story. Concrete triggers/roles. No implementation details in body. DoD stays in templates.
