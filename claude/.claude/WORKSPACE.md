# Workspace Layout
Repos live at `$WORKSPACE_ROOT/<group>/<repo>`. Two levels, never deeper.

- **Find before clone**: Locate a repo with `find "$WORKSPACE_ROOT" -mindepth 2 -maxdepth 2 -type d -name '<repo>'`. Confirm a match with `git -C <dir> remote get-url origin`: the owner must be the requested one, or you for a fork. Clone only when nothing matches. Never clone a second copy.
- **Clone**: `git clone <url> "$WORKSPACE_ROOT/<group>/<repo>"`. When no group fits, ask; do not invent one.
- **Forks**: From `$WORKSPACE_ROOT/oss`, run `gh repo fork --clone <url>`, then `cd <repo>`. `origin` is the fork and `upstream` is the original. Run `git fetch upstream`, then branch from `upstream/<default-branch>`. This overrides the `origin` base rule for forks. Never clone the original separately.
- **Groups**:
  - `<github-username>` (the user's GitHub username, from `gh api user -q .login`): own dotfiles, overlay, homelab, skills, side projects.
  - `oss`: forks and clones of other people's repos.
  - `learning`: courses and reference collections.
  - `scratch`: throwaway clones and loose files.
  - `zirekhq`, `hominux`, `ebbwise`, `renas`: repos of that organization or owner. Each repo lives in exactly one group.
- **Group rules**: A group folder may hold a `CLAUDE.md`. Claude loads it for every repo below it, forks and third-party clones included, so put rules for repos you cannot add an instruction file to there.
- **Dotfiles repos**: Edit `$WORKSPACE_ROOT/<github-username>/dotfiles`, `dotfiles-overlay` and `ustekai-skills`, never `~/.dotfiles` or `~/.dotfiles-overlay`, which are live checkouts that `dfctl propose` saves. Branch from `origin/main`. Never run `dfctl apply` or `stow` from a worktree.

# Worktrees
Work in the repo's clone under `$WORKSPACE_ROOT`, never in a live checkout in `$HOME` such as `~/.dotfiles` or `~/.dotfiles-overlay`. "Main checkout" means that clone. Work in it when all of these hold: it is on the default branch, it has no modified or staged tracked files, and no other session or agent is using the repo. Untracked files do not count. Branch from the fetched `origin/<default-branch>` (`upstream/<default-branch>` for a fork), and switch back to the default branch when the work is pushed. Switch with `--no-overwrite-ignore`, so an ignored file is never overwritten; when the switch fails, create a worktree instead. Otherwise create a worktree, as described below. This overrides a skill's worktree default.

Create all worktrees in `<repo>/.claude/worktrees/<slug>`, where `<repo>` is the main checkout. Use the native worktree tool; otherwise `git worktree add <repo>/.claude/worktrees/<slug> -b <branch> origin/<default-branch>` (`upstream/<default-branch>` for a fork). Never use `.worktrees/`, `<repo>-wt/`, sibling folders or `/tmp`. This overrides skill defaults. Before creating one by hand, run `git -C <repo> check-ignore -q .claude/worktrees/x`; if it fails, add `.claude/worktrees/` to `<repo>/.git/info/exclude`.

