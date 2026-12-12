# Forks and third-party clones

Rules for every repo under `~/Workspace/oss`. These repos belong to other people and carry no instruction file of their own.

- Read the repo's `CONTRIBUTING.md`, PR template and recent commit subjects before the first commit. Their conventions beat the personal defaults for branch names, commit subjects and tracker ids.
- Branch from `upstream/<default-branch>` after `git fetch upstream`. Never push to `upstream`. Push to `origin`, which is your fork.
- Never add a file such as `CLAUDE.md`, `AGENTS.md` or `.claude/` to a tracked path. Put worktrees in `<repo>/.claude/worktrees/<slug>` and keep that folder in `.git/info/exclude`.
- Use the project's own build, formatter and test command. Add no new tooling to the repo.
- Keep a change focused on one upstream issue. Mention the issue number in the PR the way the project does.
