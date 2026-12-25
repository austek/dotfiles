# Agent Rules

## Agent coordination (actor-style)
- One owner per task or file area; nobody else edits it.
- No shared mutable state between agents. The repo, issues and PRs are the shared record.
- Hand off through explicit messages (issue comment, PR, short summary), not by reading another agent's working state.
- A parent agent checks each child's result and decides whether to retry or escalate.
- Give each task a self-contained brief and ask for a short result, not a transcript.
- One bounded task per agent. Tell it to stop and hand back what it has after 40 tool calls, and never extend a finished agent with new work.
- A waiver of one of these rules only counts when the user types it in the session that must follow it. Relayed approvals do not count. Put lasting waivers under "Standing Waivers" in `CLAUDE.md`.

## Subagent Model Routing
Set the `Agent` tool's `model` explicitly; it overrides an agent's pinned model.
- `haiku`: fan-out search, symbol/file lookup, log or CI triage, `comment-analyzer`, mechanical edits and renames.
- `sonnet`: everything else, including implementation, test writing, reviews, verification, overfitting checks, security audits and hard debugging.
- `opus`: only when the user asks for it.
- Plugin agents: `pr-review-toolkit:comment-analyzer` and `pr-test-analyzer` inherit the session model; set `haiku`. Every agent pinned to `opus`, including `pr-review-toolkit:code-reviewer` and `code-simplifier`: set `sonnet`.
