# Code Modernization plugin and its pane

Read this before running any `/code-modernization:*` command or explaining the pane. Checked against plugin 1.2.0; on a newer version, check the plugin's `README.md` and `hooks/README.md` first.

## Use the plugin as designed, with the pane on
- Every build path writes new or copied code under `modernized/`: `transform` (rewrite), `uplift` (version move), `reimagine` (new architecture).
- Build through those commands so the pane updates from their output. Never turn the pane off, and never replace a build command with direct edits to the source tree.
- Each brief phase names exactly one of those commands and `Modules:` ids from `topology.json`. Never write `Command: none` or "no command applies".
- The pane marks a module done once, so a module listed in two phases ticks both. Plan each module in one phase.
- If the work fits no build path, or `topology.json` has too few modules to fill the brief's 3 phases, stop before writing the brief, say so, and let the user choose how to reshape it.

## Order of work
Run `/code-modernization:modernize <system>` to start, and `/code-modernization:modernize-status <system>` whenever unsure.

`preflight` → `assess` → `map` → `extract-rules` → `review` → `brief` → `transform` | `uplift` | `reimagine` → `verify` → `harden`

- A version move may skip `extract-rules` and `review`.
- Run `verify` after each built module, ideally in a fresh session, before starting the next one.
- `<system>` uses letters, digits, `-` and `_`. Pass `--source <path>` to `preflight` to link the code at `legacy/<system>`.

## Workspace setup
- Add `.claude/settings.json` rules: allow `Edit(analysis/**)` and `Edit(modernized/**)`, deny `Edit(/legacy/**)`. If `legacy/<system>` is a symlink, deny its real path too.
- Commit `analysis/` and `modernized/` yourself when the user asks; the commands never commit.
- Fan-out steps start many agents. Tell the user the count and follow the agent limits in `CLAUDE.md`.

## Decisions only a person makes
Never answer, tick or sign these:
- the five preflight answers
- verdicts on flagged rules
- brief approval
- accepting a difference between old and new
- exit criteria and the verification sign-off
- applying the security patch

Never edit `legacy/`, an output or a result to improve a verdict.

## What the pane needs (rewrite track)
Start with `CLAUDE_CODE_ENABLE_FUNCTION_HOOKS=1 claude`. The pane opens by itself on a terminal at least 144 columns wide once `analysis/` exists. `/modernize-panel` shows or hides it; `/modernize-panel json` prints what it read.

It reads files only. For progress to show:
- **Brief phases:** each is `#### Phase N — <name>` with `Command:`, `Modules:` and `Exit criteria:`. `Modules:` holds ids exactly as in `topology.json`; file paths or job names that are not ids never match.
- **Module folders:** one per module, directly under `modernized/<system>/`, named after the module's id. One folder per application layer or component group matches nothing unless that is a module id.
- **Code:** under `src/main`, `src`, `app` or `lib` inside the folder.
- **Tests:** a real report inside the folder: JUnit XML or `.trx` (for example `target/surefire-reports`, `build/test-results/test`), or `.modernize/test-report.json`.
- **Notes:** `TRANSFORMATION_NOTES.md` in the folder, with an architecture review section.

A module is done with green tests and notes. A phase is done when every module it lists is done. Ticking exit criteria changes only the `N/M checks` count.

The `uplift` and `reimagine` tracks read their own files. The pane follows whichever track has the newest files; pin it with the `track` option.

## Reading the pane
- **Next** is derived from folders, not from the brief's ticks. Check it against the brief before running it: for work built elsewhere it can point at rebuilding finished work.
- **scaffolded:** a folder with no test report and no tests.
- **changed since verified:** rerun `verify`.
- **marked wrong** under Attention: a count of recorded rule verdicts, kept even after the code is fixed.
- If the pane disagrees with the files, report why. The files are the record.

## Never do this to move the pane
Do not create folders, copy test reports or write notes for code that was not built there. It records a rewrite that did not happen and puts copies in front of `verify`.

## Pane options
Set in `/config`: `system`, `track` (`auto`, `transform`, `uplift`, `reimagine`), `panel` (`auto`, `command`, `off`), `xray`, `commandPrefix`, `legacyDir`.
