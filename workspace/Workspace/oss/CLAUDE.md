# Forks and third-party clones

Rules for every repo under `~/Workspace/oss`. These repos belong to other people and carry no instruction file of their own.

- Read the repo's `CONTRIBUTING.md`, PR template and recent commit subjects before the first commit. Their conventions beat the personal defaults for branch names, commit subjects and tracker ids.
- Check `git remote -v` first. In a fork, `origin` is your fork and `upstream` is the original: run `git fetch upstream`, branch from `upstream/<default-branch>`, never push to `upstream`, and push to `origin`.
- In a plain clone, `origin` is the original and there is no `upstream`. Branch from `origin/<default-branch>` and push nothing to `origin`. To contribute, ask first, then run `gh repo fork --remote` from the clone. It renames the original to `upstream` and adds your fork as `origin`, so the fork rule above applies.
- Never add a file such as `CLAUDE.md`, `AGENTS.md` or `.claude/` to a tracked path. Put worktrees in `<repo>/.claude/worktrees/<slug>` and keep that folder in `.git/info/exclude`.
- Use the project's own build, formatter and test command. Add no new tooling to the repo.
- Keep a change focused on one upstream issue. Mention the issue number in the PR the way the project does.
