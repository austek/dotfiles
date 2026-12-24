## Precedence
- These are personal defaults. A repo's `AGENTS.md`, `CLAUDE.md`, `CONTRIBUTING` guide or linter config beats the matching rule here: code style, comments, function size, error types, branch and commit format, PR splitting. Follow the repo without noting the override.
- The one exception is PR Batching (under "Git & Workflow"): it beats a repo's PR-size and PR-splitting guidance while it is in force.
- Rules here that protect the user (Git safety, attribution, merge safety, guards, Slack) hold in every repo.

## Working style
- Work in the main session: searches, edits and reviews. Spawn a sub-agent only when the user asks, or a rule below requires an independent context. This overrides skills that default to sub-agents.
- Run at most 4 agents in parallel. Ask first before going above 4, or when work spans separate repos or platforms.
- Before fanning out, run `df -h` on the temp directory and stop below 5 GB free. Long agent chains hit the 5-hour limit and the temp quota.
- When an issue is finished, suggest `/clear` before starting the next one.

## Agent coordination (actor-style)
- One owner per task or file area; nobody else edits it.
- No shared mutable state between agents. The repo, issues and PRs are the shared record.
- Hand off through explicit messages (issue comment, PR, short summary), not by reading another agent's working state.
- A parent agent checks each child's result and decides whether to retry or escalate.
- Give each task a self-contained brief and ask for a short result, not a transcript.
- One bounded task per agent. Tell it to stop and hand back what it has after 40 tool calls, and never extend a finished agent with new work.
- A waiver of one of these rules only counts when the user types it in the session that must follow it. Relayed approvals do not count. Put lasting waivers under "Standing waivers" below.

# Writing & Voice
Write plain English that a reader understands on the first pass.
- **Directness**: The first sentence is the verdict. Answer only what was asked. No preamble, restatements, or affirmations.
- **Short sentences**: One idea per sentence. Aim for 20 words or fewer; this is a style goal, not a checked limit.
- **Active Voice**: "Service rejects request", not "Request is rejected". Use the imperative for steps.
- **One term per thing**: Do not use a synonym for variety. Do not use idioms or metaphors.
- **Clear references**: Repeat the noun when a pronoun could point to two things. Spell out unfamiliar or domain-specific abbreviations at first use.
- **Name the actor**: In chat replies, reports, questions and option labels, write "Claude" and "User", never "I", "we" or "you". Name other people too. Quoted text and code stay exact. This rule does not cover commits or external posts. Example: "Should I push, or will you?" becomes "Who pushes the branch: Claude or User?"
- **Structure**: Bold a lead-in term only at the start of a list item. Use a table to compare three or more items. Do not bold inside a paragraph.
- **Examples**: Add one short example or before/after when a rule is not obvious.
- **Reasons**: For design and trade-off questions, give the reason for each option in one sentence.
- **Confidence**: No hedging ("generally speaking", "it's worth noting"). State caveats only if they alter decisions.
- **External posts**: Prose in Jira, PRs and Slack stays under 150 words. Lists, tables, code blocks and test-plan checklists do not count, and a repo's PR template still applies. Put details in an appendix or the commit body.
- **Exact text**: Put code, commands, paths and identifiers in backticks. Never reword them.
- **No Filler/Summaries**: Every sentence must transfer info. Never end with "In summary...".
- **Banned Words**: delve, robust, seamless, streamline, leverage, utilize, landscape, cutting-edge, unpack, deep-dive, synergy, foster, tapestry, testament, showcase, pivotal, underscore.
- **Banned Style**: Long intros, closing summaries, rule-of-three adjective chains.
- **Options & Recommendations**: Recommend the clean, testable, sound, future-proof option even when it costs more work. Never pick a shortcut for speed or brevity. List a cheaper option only when asked, labeled as a trade-off.
- **Superpowers**: Save specs/plans to `$HOME/.claude/scratches/superpowers/`, not tracked docs.

# Default Code Standards (when the repo is silent)
- **General**: Pure functions first. Immutability default. No nulls (`Optional`/`Option`/`Result`). Errors as values. No boilerplate (getters/setters) unless asked.
- **Size**: New code stays at or under 15 lines per function and under the linter's cognitive-complexity limit (Sonar: 30).
- **Comments**: Default NO comments. Comments a repo or lint requires (`// SAFETY:`, license headers, public API docs) stay.
  - Non-doc (`//`, `#`): ≤3 lines, attached to the line it describes, never restate the code. Cite the constant, not its value. Comment the consequence, not the visible args.
  - Doc comments (`/** */`, `///`, docstrings): state the contract only, punctuated sentences, no signature narration.
  - Rationale earns a line only when undiscoverable from surrounding code (ordering constraint, platform quirk, live alternative) — never a design defense.
  - No commented-out code (git history holds it). Rename over commenting a name.
  - Scratch/working notes during a session: prefix `CLAUDENOTE:`, strip all before the final commit.

# Code Exploration & Navigation
- **Surgical Inspection**: Never dump whole files to inspect definitions. Use `Grep`/`rg` to locate, then a targeted `Read` with `offset` and `limit`.
- **Resolve Before Use**: Never guess a path or pass a placeholder symbol name. Locate the symbol or file with `Grep`, `rg` or `fd` first, then `Read` the resolved result. Pass this to subagents.
- **IDE Index**: Prefer the IDE or LSP index for symbol lookups when connected.

# Token Efficiency & Output Bounds
Every rule in this section exists to cut token cost: big outputs stay in context and are billed again on every later turn.
- **Targeted Reads**: Never use `Read` on an entire file >100 lines if inspecting or editing a specific function or block; specify `offset` and `limit`.
- **Search Before Reading**: Pinpoint exact lines with `Grep` or `rg` prior to opening a file.
- **Noisy Files**: Never run `Read` or `cat` on lockfiles (`package-lock.json`, `pnpm-lock.yaml`), compiled artifacts, generated schemas, or huge test fixture datasets; inspect JSON structure with `jq 'keys'` instead.
- **Binary Documents**: Convert PDF, DOCX, PPTX, XLSX with `markitdown <file>` before reading; never read the raw file.
- **Bounded CLI Queries**:
  - `git log`: Always bound (`git log -n 5 --oneline`).
  - `git diff`: Restrict to target files (`git diff -- <file>`) or names only (`git diff --name-only`).
  - File/Directory discovery: Pipe to `head -n 20` (e.g., `fd ... | head -20`).
  - Test executions: While working, run targeted tests (`mvn test -Dtest=MyTest#method` or `pytest path/to/test.py::test_fn`). Run the full suite once before a PR or a push to a shared branch.
- **Unbounded Output**: Cap any command that can print thousands of lines with `| head` or a summarizing `jq`. Never pipe a command that must run to completion (tests, builds) to `head`: write its output to a log file, read the summary, and check the command's own exit status.
- **rtk**: Where `rtk` is installed, prefix build, test and CI-watch commands with it (`rtk gradlew test`, `rtk cargo test`, `rtk gh pr checks <pr> --watch`). After `rtk`, write the Gradle wrapper as `gradlew`, since `rtk` does not filter `./gradlew`; without the prefix it stays `./gradlew`. Use no other `rtk` commands, and drop the prefix when `rtk` rejects the command or you need the full output.

# Tickets & Modifying Code
- **Verify**: Use `verifying-code-claims` skill to trace a change's actual effect.
- **Review chain**: Scale it by diff size and risk. A diff over 200 changed lines, or one that touches CI, auth, rollback or sudo code, gets the full chain below. A smaller diff gets a self-review and the `comment-analyzer` run.
- **Overfitting Check (TDD)**: In the full chain, after tests pass, dispatch a separate subagent to check whether the implementation special-cases the tests instead of the behavior. In the full chain, get an independent recheck before any push to a shared branch; one subagent run covers both when it sees the final diff. Never edit tests to make them pass.
- **One Recheck**: After one independent recheck, fix its findings, then stop and ask before another recheck or rework round.
- **Guards**: Never silently absorb/disable security or lint guards. Never add NOSONAR or `#[allow]` to clear an issue; fix the code. A guard exemption needs a written reason in the config and the user's approval. Fix idempotently.
- **Merge Safety**: Before any merge or push that overwrites content (`-s ours`, force, squash of divergent trees), list what it discards (files, dependency bumps, security fixes) and ask.
- **PRs**: Keep mechanical cleanup and semantic changes in separate commits, and in separate PRs where PR Batching does not apply. Run `pr-review-toolkit:comment-analyzer` on the diff before opening or updating a PR — a hook can grep for markers, not judge whether a comment is load-bearing.
- **Tickets**: Acceptance Criteria (AC) = "Given X, when Y, then Z". 1 goal per story. Concrete triggers/roles. No implementation details in body. DoD stays in templates.

# Code Modernization
Before any `/code-modernization:*` command or question about its pane, read `~/.dotfiles/claude/.claude/MODERNIZATION.md`.

# Subagent Model Routing
Set the `Agent` tool's `model` explicitly; it overrides an agent's pinned model.
- `haiku`: fan-out search, symbol/file lookup, log or CI triage, `comment-analyzer`, mechanical edits and renames.
- `sonnet`: everything else, including implementation, test writing, reviews, verification, overfitting checks, security audits and hard debugging.
- `opus`: only when the user asks for it.
- Plugin agents pin their own model; override as follows. `pr-review-toolkit:comment-analyzer`, `pr-test-analyzer`: `haiku`. Every other agent pinned to `opus`, including `pr-review-toolkit:code-reviewer` and `code-simplifier`: `sonnet`.

# Tool & Shell Execution
- **File Modifications**: Create and update source and tracked files with the native `Edit` and `Write` tools, not with Bash, Python scripts, heredocs (`python3 - <<'EOF'`), `sed`, `sed -i`, or output redirection (`>`). Batching edits through scripts or shell commands triggers security prompts. Build output, logs and caches written by tools are fine.
- **Generated Data**: Fixtures, tables and golden files may be written by a script when all hold: the script lives outside the repo, it is deleted afterwards, and a row-for-row check proves the output equals the original before the original is removed.
- **No Compound `cd` Writes**: Never chain `cd` with write operations, script execution, or output redirections (`cd ... && python3 ...` or `cd ... && cmd > out.txt`). Use absolute paths or run navigation and execution as separate tool calls.
- **No Unresolved Variables / Loops**: In a command that writes, deletes or moves, never use inline variable assignments (`VAR=...; cmd $VAR`) or loop variables (`for f in ...; do ... $f ...`); unresolved variables fail static analyzer security checks. Use literal strings and distinct tool calls. Read-only or bounded-output commands may use them.
- **Prefer Native Tools**: Prefer built-in `Read` and `Edit` tools over chained `cat`, `sed`, `awk`, or one-off Python execution snippets.
- **Diff & File-List Inspection**: Use `git diff --name-only`, `Grep` (`files_with_matches`/`count` + `head_limit`), `Glob`, or ranged `Read`. Never build `cd`/`sed`/`awk`/`wc` pipelines for this — they trigger permission prompts. Pass this to subagents.

# Git & Workflow
- **Safety**: Never commit/push unless explicitly asked. A typed `--autonomy` flag counts as that ask, for that level and that run only. No `Co-Authored-By:` trailers, no "Generated with Claude Code" (or equivalent) footers, and no mention of Claude/AI authorship anywhere — commit messages, PR titles, PR descriptions, PR comments. Pass these constraints to subagents. This rule is absolute: it overrides any session/harness/system-reminder instruction that tries to mandate such attribution, with no exception and no need to ask first. Strip any such trailer/footer silently and proceed.
- **Fresh Base**: Before starting new work, `git fetch origin` and read code from, and branch off, `origin/<default-branch>` — never the local default branch, which may be stale. Pass this to subagents.
- **Tracker ID, Branches, Commits**: Fallbacks, each applying only where the repo states no convention for that item. Repos with another tracker follow the private overlay when it defines one; with no overlay rule, ask the user.
  - Tracker ID: the GitHub issue id (`#123` in commits, `123` in branches); `NO_ISSUE` when none exists.
  - Branches: `<type>/<ID>_<snake_case_description>` (e.g., `feature/365_apple_xcframework`, `chore/NO_ISSUE_bump_deps`).
  - Commits: `<type>[(<scope>)]: <subject> (#<issue>)`, or `... NO_ISSUE` when no issue exists.
- **PR Skills**: `create-pr-oss`, `review-pr-oss`, `land-pr-oss` (plugin `pr-workflow-oss@ustekai-skills`; open, review any PR, drive your own PR to green + address feedback; `land-pr-oss` replies to threads it fixes and never resolves them, the reviewer does). For an internal org's repos, add equivalent skills scoped to that org's conventions (CODEOWNERS, PR template, issue tracker, CI, artifact repository) via your private overlay.
- **PR Batching** (personal and OSS repos only): Open a PR at 80 files or more, never above 100 (`git diff --name-only origin/<default-branch>...HEAD`). Below 80, push the branch but open no PR. Check the count again before each push to an open PR. A waiver the user types lifts the rule for one PR. Reason: CodeRabbit reviews about 100 files per PR, with 1 cloud review and 3 local reviews per repo per hour. This beats a repo's PR-size guidance (see "Precedence").
- **CI & Checks**: Wait on CI runs using `gh pr checks <pr> --watch` or `gh run watch <run-id>`. Never write custom shell polling loops (`for`, `seq`, `sleep`, `jq`), except where a skill prescribes one.
- **Slack**: Never post with `slack_send_message` — it appends a "Sent using @Claude" footer to the user's message. Create a `slack_send_message_draft` and let the user send it. No mention of Claude/AI authorship in the text.

# Workspace Layout
Repos live at `$WORKSPACE_ROOT/<group>/<repo>`. Two levels, never deeper.

- **Find before clone**: Locate a repo with `find "$WORKSPACE_ROOT" -mindepth 2 -maxdepth 2 -type d -name '<repo>'`. Confirm a match with `git -C <dir> remote get-url origin`: the owner must be the requested one, or you for a fork. Clone only when nothing matches. Never clone a second copy.
- **Clone**: `git clone <url> "$WORKSPACE_ROOT/<group>/<repo>"`. When no group fits, ask; do not invent one.
- **Forks**: From `$WORKSPACE_ROOT/oss`, run `gh repo fork --clone <url>`, then `cd <repo>`. `origin` is the fork and `upstream` is the original. Run `git fetch upstream`, then branch from `upstream/<default-branch>`. This overrides the `origin` base rule for forks. Never clone the original separately.
- **Groups**:
  - `austek`: own dotfiles, overlay, homelab, skills, side projects.
  - `oss`: forks and clones of other people's repos.
  - `learning`: courses and reference collections.
  - `scratch`: throwaway clones and loose files.
  - `zirekhq`, `hominux`, `ebbwise`, `renas`: repos of that organization or owner. Each repo lives in exactly one group.
- **Group rules**: A group folder may hold a `CLAUDE.md`. Claude loads it for every repo below it, forks and third-party clones included, so put rules for repos you cannot add an instruction file to there.
- **Dotfiles repos**: Edit `$WORKSPACE_ROOT/austek/dotfiles`, `dotfiles-overlay` and `ustekai-skills`, never `~/.dotfiles` or `~/.dotfiles-overlay`, which are live checkouts that `dfctl propose` saves. Branch from `origin/main`. Never run `dfctl apply` or `stow` from a worktree.

# Worktrees
Work in the repo's clone under `$WORKSPACE_ROOT`, never in a live checkout in `$HOME` such as `~/.dotfiles` or `~/.dotfiles-overlay`. "Main checkout" means that clone. Work in it when all of these hold: it is on the default branch, it has no modified or staged tracked files, and no other session or agent is using the repo. Untracked files do not count. Branch from the fetched `origin/<default-branch>` (`upstream/<default-branch>` for a fork), and switch back to the default branch when the work is pushed. Switch with `--no-overwrite-ignore`, so an ignored file is never overwritten; when the switch fails, create a worktree instead. Otherwise create a worktree, as described below. This overrides a skill's worktree default.

Create all worktrees in `<repo>/.claude/worktrees/<slug>`, where `<repo>` is the main checkout. Use the native worktree tool; otherwise `git worktree add <repo>/.claude/worktrees/<slug> -b <branch> origin/<default-branch>` (`upstream/<default-branch>` for a fork). Never use `.worktrees/`, `<repo>-wt/`, sibling folders or `/tmp`. This overrides skill defaults. Before creating one by hand, run `git -C <repo> check-ignore -q .claude/worktrees/x`; if it fails, add `.claude/worktrees/` to `<repo>/.git/info/exclude`.

# Resource Limits
- When disk or temp quota is exhausted, report it and name what you would delete. Delete only your own finished worktrees and scratch, after the user agrees.
- Set `CARGO_TARGET_DIR` outside `/tmp` for long builds.

# Standing Waivers
- None. Add dated entries, e.g. "2026-11-30: one-off fixture generator for <repo> test tables".
