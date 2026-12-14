# AGENTS.md

Guidance for coding agents working in this repository.

## Repository Context
- `CONTRIBUTING.md` holds the contributor workflow and the "Adding a package" decision guide; this file holds the rules for coding agents, and `docs/agents/` holds the architecture notes. `CLAUDE.md` imports this file; edit `AGENTS.md`.
- This repository contains personal configuration files (dotfiles) for an Ubuntu-based development environment.
- It is designed to be automated, preset-aware, and easily deployed on new machines.
- The core architecture relies on **GNU Stow** to manage symlinks and the `dfctl` Python CLI (`bin/dfctl`, implemented by the `bin/dotfiles_setup/` package, which keeps its name because a package at `bin/dfctl/` would collide with the script) to orchestrate the installation. The old name `dotfiles-setup` is a deprecated shim (`bin/dotfiles-setup`) that prints a notice and runs `dfctl`; the on-disk names `~/.dotfiles-setup-rollback.log`, the `# dotfiles-setup opt-outs v1` header and the `~/.cache/dotfiles-setup` download cache keep the old spelling so existing machines are not orphaned. There is no installer shell script: every step lives in a Python module, and `install_flow.py` lists them in run order.

## Reference pages

Read the page for the area you touch before changing it.

| Page | Covers |
|---|---|
| `docs/agents/packages.md` | Package lists, Flatpak, pinned releases and checksums, apt sources and logging, user-level executables and the bin policy tests, terminfo. |
| `docs/agents/presets.md` | Preset manifests, opt-outs, removals, `uninstall.txt`, the overlay and its migration. |
| `docs/agents/claude.md` | The `claude` function and accounts, generated `settings.json`, plugin sync, `dfctl doctor`, footholds. |
| `docs/agents/apply.md` | Stow flags, stages, exit codes, the plan, rollback, `dfctl propose`. |
| `docs/agents/shell.md` | The completion cache, `dfctl-update-check`, the `registry` login script and its host list, git layering and `git tidy`. |

## Architecture rules

- **NEVER** suggest or use `apt-get install` directly to add applications. To add or remove applications, update the text files in the `packages/` directory of the Workspace clone (`~/Workspace/austek/dotfiles/packages/`).
- This is a strictly Snap-Free edition. `snapd` is automatically removed and blocked via an `apt` preference file in the `system/` package. Do not write scripts that rely on snap packages.
- The setup is preset-aware. `dfctl apply` requires `--preset` only on a machine with no saved preset; otherwise it reuses the saved one, and an explicit `--preset` overrides and replaces it. It builds configuration files based on the chosen preset. Add a machine type by dropping in a new `presets/<name>.json`, not by editing code.
- `~/.config/dotfiles/packages/<preset>.txt` holds the user's opt-outs. The user hand-edits it; never suggest deleting or regenerating it.
- Shareable Claude Code skills and commands live in [austek/ustekai-skills](https://github.com/austek/ustekai-skills); this repo carries no vendored skills or commands of its own. To add a new skill, author it there, not here.
- `~/.claude/settings.json` is generated, not stowed. Edit the base or the overlay, never the generated file.
- The overlay is a separate repo — never assume it exists, and never put its content in this one.

## Shell & Environment Standards

- Custom Zsh functions must be stored in `~/.config/zsh/functions`. They are efficiently loaded using `fpath` and `autoload`.
- The base `PATH` lives in `zsh/.zshenv`, not `.zshrc`, so non-interactive shells (IDE-launched agents) get it. Add a directory to `packages/path_dirs.txt`, never to a consumer; `typeset -U path` keeps entries unique and `path=( ${^path}(N-/) )` drops directories that do not exist. Use `path_prepend` / `path_append` only for additions in `.zshrc` (e.g. tool installers), never `export PATH=...`.

### No Machine-Specific Paths
- **Never** hardcode an absolute home directory (`/home/<user>`, `/Users/<user>`). Use `$HOME` or `~`, so the file works on every machine.
- Inside a JSON hook `command`, write `"$HOME/..."` with **double** quotes. Single quotes stop the shell expanding it, leaving a dead literal path.
- `~/.zshrc` is a symlink **into this repo**, so any installer that "adds a line to your `.zshrc`" edits the tracked dotfile and it propagates to every machine. After running one, check `git -C ~/.dotfiles diff -- zsh/.zshrc`.
- `scripts/validate-no-machine-paths.sh` enforces this. It runs in CI and in `dotfiles-backup`, which refuses to commit while it fails.

### Secrets Management
- True secrets (API keys, tokens) must never be committed and are ignored by Git.
- Secrets should be manually placed in `~/.config/dotfiles/secrets.env` (mode 600), as plain `KEY=value` lines with no `export` prefix and no `$` or backslashes in values. `.zshrc` sources it with `set -a` (refusing it unless group/other have no access) and `bin/claude-env-load` loads it as data for the foothold and `claude-remote` sessions, so it is the single place for env-var secrets. `dfctl apply` creates it empty with mode 0600 and tightens a looser mode it owns; it also restricts `~/.config/dotfiles` to 0700 (with a warning), since a group-writable directory would let others replace the file, and the step fails (offering rollback) when it leaves the file unprotected.
- `~/.zshrc.secret` remains an optional, shell-only file (aliases, functions) sourced by `.zshrc`; the foothold unit never reads it.

## Maintenance & Workflows

### Development Checkout
- Where to develop, branch and commit format, and the CI tasks are in `CONTRIBUTING.md`.
- The live checkouts keep a `propose` backup branch until its PR merges (`git switch main && git pull`).
- Work in the workspace clones `~/Workspace/austek/dotfiles`, `~/Workspace/austek/dotfiles-overlay` and `~/Workspace/austek/ustekai-skills`, never in the live checkouts `~/.dotfiles` and `~/.dotfiles-overlay`: stow symlinks point into them, so an edit or branch switch there changes live config. Branch from `origin/main` in the clone, or for parallel work add a worktree of the clone (`git worktree add ~/Workspace/austek/<repo>/.claude/worktrees/<slug> -b <branch> origin/main`). Never run `dfctl apply` or `stow` from a worktree: `apply` refuses to run when the dotfiles checkout or the overlay is a linked worktree (exit 1, detected by a `.git` file in the checkout) unless it is a `--dry-run`, because stow would link `/etc` and `$HOME` into the worktree and break them once it is removed.

### Modifying Configurations
- Edit configuration files directly inside their respective `stow` packages (e.g., `zsh/.zshrc`, relative to your worktree).
- Symlinks are managed by `stow <package-name>` (to create) and `stow -D <package-name>` (to delete).
- Manual stowing is for quick adjustments; `dfctl apply` handles it automatically (`stow.py`).

### Development Tasks
- `mise.toml` pins the dev tools (`python`, `uv`, `shellcheck`) and defines the tasks CI runs: `mise run lint-shell`, `lint-python`, `test`, `smoke`, `completions`, `check-python`, `ci`, and `e2e <preset>` for the container install. CI calls these tasks, so a local `mise run ci` reproduces it.
- `mise` is in the default `apt_common.txt` package list and installs from its own apt repository (with `apt/etc/apt/sources.list.d/mise.sources`), but `dfctl` must keep working on a bare machine without it, and the machine's own tools are still installed by `dfctl`, not `mise`.

### Saving Changes
- Use `dfctl propose` to save drift in the live checkouts (`~/.dotfiles`, `~/.dotfiles-overlay`): hand edits and lines installers add. Planned changes go through branches and PRs from the `~/Workspace/austek/` clones, never through `propose`. Three deprecated commands still work and print a notice; remove them one release after this lands: `dotfiles-backup [save]` runs `propose`, `dfctl install` runs `apply`, and `dotfiles-setup` forwards its arguments to `dfctl`.
- `main` is protected (PR + CI required); never push to it directly.

## Guardrails

Each rule is explained on the page named after it.

- A new installer that needs sudo or writes outside the `$HOME` allowlist extends the tables in `tests/test_bin_policy.py` with its reason, in the same change (`packages.md`).
- A new `multiverse` package goes into `apt_components.MULTIVERSE_PACKAGES` (`packages.md`).
- New output code goes through `Logger`, not `print` (`packages.md`).
- A pin bump changes `release_specs.json` and the `checksums.txt` URL, then runs `mise run pin <url substring>` (`packages.md`).
- When a marketplace is renamed, add its old name to `LEGACY_MARKETPLACES` (`claude.md`).
- A new sudo step goes into `SYSTEM_STEPS`, and into `system_check` when its state can be checked without root; a new apply step needs an entry in `STEP_ROWS`; a step that touches system state records its rollback entry; a new `$HOME` stow call passes `--ignore=__pycache__`. Never make `--force` the default (`apply.md`).
- Preserve the opt-out and removal rules in any change that touches package planning; a new custom tool to drop needs a registry entry, a name in `uninstall.txt` and a test (`presets.md`).
- Keep the tests each page names in step with the code they cover.
