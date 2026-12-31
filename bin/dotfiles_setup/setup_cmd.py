"""`dfctl setup`: asks the first-run questions, saves the answers, then runs `dfctl apply`."""
from __future__ import annotations

import argparse
import signal
import sys
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from dotfiles_setup import foothold, overlay, state
from dotfiles_setup.env import Env, _tooling
from dotfiles_setup.github_profile import Account
from dotfiles_setup.identity import (
    Identity,
    Signing,
    config_error,
    has_includes,
    overlay_supplies_identity,
    write_identity,
)
from dotfiles_setup.install_cmd import refuses_worktree
from dotfiles_setup.install_flow import INTERRUPTED_EXIT_CODE
from dotfiles_setup.log import Logger
from dotfiles_setup.plan_confirm import DECLINED_EXIT_CODE
from dotfiles_setup.rollback import RollbackLog
from dotfiles_setup.secrets_env import ensure_secrets_env, secrets_path
from dotfiles_setup.secrets_file import has_secret, set_secret
from dotfiles_setup.setup_answers import SavedAnswers, load_answers, save_answers
from dotfiles_setup.setup_prompts import Prompts, yes_no
from dotfiles_setup.setup_questions import (
    CLAUDE_API_KEY,
    GITHUB_TOKEN,
    Access,
    ask_identity,
    ask_overlay,
    ask_preset,
    ask_remote_control,
    ask_secrets,
    ask_signing,
)
from dotfiles_setup.setup_ssh import (
    DEFAULT_KEY,
    SKIP,
    KeyEvents,
    ask_key,
    can_create,
    local_conf_lines,
    usable_keys,
)
from dotfiles_setup.tooling import Tooling

NO_TERMINAL_EXIT_CODE = 2
SECRETS_LABEL = "~/.config/dotfiles/secrets.env"


@dataclass(frozen=True)
class Answers:
    preset: str
    public_key: Path | None
    overlay_root: Path | None
    identity: Identity | None
    signing: Path | Signing
    remote_control: bool
    secrets: tuple[tuple[str, str], ...] = field(repr=False)
    state_stamp: str | None = None


def _gitconfig(home: Path) -> Path:
    return home / ".gitconfig.local"


def _content(path: Path) -> bytes | None:
    """None for a file that cannot be read and for anything but a regular file, such as a named pipe."""
    try:
        return path.read_bytes() if path.is_file() else None
    except OSError:
        return None


def _snapshot(home: Path) -> dict[str, object]:
    root = overlay.find_overlay_root()
    return {
        f"~/.ssh/{DEFAULT_KEY}": can_create(home),
        **{f"~/.ssh/{key.name}": True for key in usable_keys(home)},
        "~/.ssh/known_hosts": _content(home / ".ssh" / "known_hosts"),
        "~/.gitconfig.local": _content(_gitconfig(home)),
        SECRETS_LABEL: _content(secrets_path(home)),
        **({} if root is None else {str(root): True}),
    }


def _edit_obstacle(t: Tooling, path: Path) -> str | None:
    error = config_error(t, path)
    if error is not None:
        return f"Git cannot read its settings: {error}\nSetup leaves ~/.gitconfig.local unchanged. Correct the error by hand."
    if has_includes(t, path):
        return (
            "~/.gitconfig.local includes other files, so setup leaves it unchanged. "
            "Set the git name, email and signing by hand."
        )
    return None


def _ask_git(t: Tooling, p: Prompts, access: Access, account: Account | None) -> tuple[Identity | None, Path | Signing]:
    if overlay_supplies_identity(access.overlay_root):
        t.logger.say("The overlay supplies the git name, email and signing settings.")
        return None, Signing.KEEP
    path = _gitconfig(t.home)
    obstacle = _edit_obstacle(t, path)
    if obstacle is not None:
        t.logger.warn(obstacle)
        return None, Signing.KEEP
    identity = ask_identity(t, p, path, account)
    return identity, Signing.KEEP if identity is None else ask_signing(t, p, path, access.public_key)


def _defaults(state_dir: Path) -> SavedAnswers:
    """The last confirmed answers, filled up from the machine state that `apply` saved."""
    machine = state.load_state(state.state_file(state_dir))
    if machine is None:
        return replace(load_answers(state_dir, None), state_stamp=None)
    last = load_answers(state_dir, machine.updated_at)
    remote = machine.remote_control if last.remote_control is None else last.remote_control
    return SavedAnswers(last.preset or machine.preset_name, last.key, remote, machine.updated_at)


def _ask_access(t: Tooling, p: Prompts, saved_key: str | None, events: KeyEvents) -> Access:
    def change_key(refused: Path | None) -> Path | None:
        return ask_key(t, p, refused.name if refused else None, events)

    return ask_overlay(t, p, ask_key(t, p, saved_key, events), change_key)


def _ask(t: Tooling, p: Prompts, env: Env, events: KeyEvents) -> Answers:
    last = _defaults(env.state_dir)
    preset = ask_preset(p, t.logger, env.dotfiles_dir / "presets", last.preset)
    logins: dict[Path | None, str | None] = {}
    access = _ask_access(t, p, last.key, replace(events, checked=logins.__setitem__))
    key, root = access.public_key, access.overlay_root
    secrets = ask_secrets(p, t.logger, secrets_path(t.home))
    login = logins.get(key)
    account = None if login is None else Account(login, dict(secrets).get(GITHUB_TOKEN))
    identity, signing = _ask_git(t, p, access, account)
    remote = ask_remote_control(p, last.remote_control, foothold.is_installed())
    return Answers(preset, key, root, identity, signing, remote, secrets, last.state_stamp)


def _git_summary(answers: Answers, home: Path) -> str:
    if answers.identity is not None:
        return f"{answers.identity.name} <{answers.identity.email}>"
    if overlay_supplies_identity(answers.overlay_root):
        return "from the overlay"
    return "unchanged" if _gitconfig(home).is_file() else "apply will ask for the identity"


def _signing_summary(answers: Answers, home: Path) -> str:
    match answers.signing:
        case Signing.OFF:
            return "off for commits and tags"
        case Signing.COMMITS_OFF:
            return "commits off, tags stay signed"
        case Signing.KEEP:
            return "unchanged" if answers.identity is not None else _git_summary(answers, home)
        case key:
            return f"commits and tags, with ~/.ssh/{key.name}"


def _overlay_replaces_git_file(answers: Answers, home: Path) -> bool:
    path = _gitconfig(home)
    return overlay_supplies_identity(answers.overlay_root) and path.is_file() and not path.is_symlink()


def _show_summary(logger: Logger, answers: Answers, home: Path) -> None:
    logger.say("\nSummary:")
    rows = (
        ("Preset", answers.preset),
        ("SSH key", f"~/.ssh/{answers.public_key.name}" if answers.public_key else "none"),
        ("Overlay", str(answers.overlay_root or "none")),
        ("Git identity", _git_summary(answers, home)),
        ("Git signing", _signing_summary(answers, home)),
        ("Remote Control", "at boot" if answers.remote_control else "off"),
        ("Secrets to save", ", ".join(name for name, _ in answers.secrets) or "none"),
    )
    for label, value in rows:
        logger.say(f"  {label}: {value}")
    if _overlay_replaces_git_file(answers, home):
        logger.warn("apply replaces your ~/.gitconfig.local with a link to the overlay's file. "
                    "The old file is kept as ~/.gitconfig.local.bak-<timestamp>, but git does not read it.")


def _save_secrets(t: Tooling, secrets: tuple[tuple[str, str], ...]) -> bool:
    """Drops an older FILE_CREATED entry for the file, because a later rollback would delete new and kept secrets."""
    path = secrets_path(t.home)
    RollbackLog.for_home(t.home).drop(f"FILE_CREATED:{path}")
    if not secrets:
        return True
    if not ensure_secrets_env(t, None):
        return False
    for name, value in secrets:
        set_secret(path, name, value)
    return True


def _save_identity(t: Tooling, answers: Answers) -> bool:
    return answers.identity is None or write_identity(t, _gitconfig(t.home), answers.identity, answers.signing)


def _to_save(answers: Answers) -> SavedAnswers:
    key = answers.public_key.name if answers.public_key else SKIP
    return SavedAnswers(answers.preset, key, answers.remote_control, answers.state_stamp)


def _save(t: Tooling, answers: Answers, state_dir: Path) -> bool:
    try:
        saved = _save_identity(t, answers) and _save_secrets(t, answers.secrets)
        if saved:
            save_answers(state_dir, _to_save(answers))
    except OSError as error:
        t.logger.error(str(error))
        saved = False
    if not saved:
        t.logger.error("Could not save the answers, so apply did not run.")
    return saved


def _shell_exit_code(returncode: int) -> int:
    """`subprocess` reports a child ended by signal N as -N; a shell reports 128 + N."""
    return returncode if returncode >= 0 else 128 - returncode


def run_apply(env: Env, answers: Answers) -> int:
    """Runs apply as a child, because apply can restart its own command line after a pull.

    Returns its exit code, or 128 + N when signal N ended it.

    Ctrl-C is left to the child, which offers its rollback."""
    remote = "--remote-control" if answers.remote_control else "--no-remote-control"
    dfctl = env.dotfiles_dir / "bin" / "dfctl"
    # The child would inherit SIG_IGN, but not a handler.
    previous = signal.signal(signal.SIGINT, lambda *_: None)
    try:
        result = env.run([sys.executable, str(dfctl), "apply", "--preset", answers.preset, remote])
        return _shell_exit_code(result.returncode)
    finally:
        signal.signal(signal.SIGINT, previous)


def _next_steps(answers: Answers, home: Path) -> Iterator[str]:
    yield "Open a new terminal to load the new shell configuration."
    yield "Check this machine: dfctl doctor"
    yield f"Add more secrets as KEY=value lines in {SECRETS_LABEL}"
    yield "To save your own changes with dfctl propose, fork the repo, then run: " \
          "git -C ~/.dotfiles remote set-url origin <your fork>"
    yield "dfctl apply pulls new commits from the repo you cloned. A fork lets you decide what arrives."
    if has_secret(secrets_path(home), CLAUDE_API_KEY):
        yield f"Give the Anthropic key to one Claude account: cl account create <name> --api-key-env {CLAUDE_API_KEY}"
    lines = local_conf_lines(answers.public_key) if answers.public_key else None
    if lines is not None:
        yield f"Put these lines in ~/.ssh/local.conf to use your key:\n{lines}"


def _ask_and_save(t: Tooling, p: Prompts, env: Env, events: KeyEvents) -> Answers | int:
    answers = _ask(t, p, env, events)
    _show_summary(t.logger, answers, t.home)
    if not yes_no(p, "Save these answers and run dfctl apply?", default=False):
        return DECLINED_EXIT_CODE
    return answers if _save(t, answers, env.state_dir) else 1


def _until_stopped(t: Tooling, p: Prompts, env: Env, events: KeyEvents) -> Answers | int:
    """The saved answers, or the exit code of the stop."""
    try:
        return _ask_and_save(t, p, env, events)
    except KeyboardInterrupt:
        return INTERRUPTED_EXIT_CODE
    except EOFError:
        return DECLINED_EXIT_CODE
    except OSError as error:
        t.logger.error(str(error))
        return 1


def _show_next_steps(logger: Logger, answers: Answers, home: Path) -> None:
    logger.say("\nSetup is complete. Next steps:")
    for step in _next_steps(answers, home):
        logger.say(f"- {step}")


def _report_stop(logger: Logger, before: Mapping[str, object], after: Mapping[str, object], *, applied: bool) -> None:
    changed = [path for path, content in after.items() if before.get(path) != content]
    if changed:
        logger.say("\nThis run already changed:")
    elif not applied:
        logger.say("\nNothing changed.")
    for path in changed:
        logger.say(f"  {path}")
    if applied:
        logger.say("\napply did not finish. Its output above shows what else it did.")
    logger.say("Running dfctl setup again is safe.")


def _apply_exit_code(logger: Logger, env: Env, answers: Answers) -> int:
    try:
        return run_apply(env, answers)
    except OSError as error:
        logger.error(f"Could not run dfctl apply: {error}")
        return 1


def _refusal(args: argparse.Namespace, env: Env, logger: Logger, *, interactive: bool) -> int | None:
    if not interactive:
        logger.error("dfctl setup asks questions, so it needs a terminal. Without one, use dfctl apply --preset <name>.")
        return NO_TERMINAL_EXIT_CODE
    if env.euid() == 0:
        logger.error("Do not run dfctl setup as root. apply asks for sudo when it needs it.")
        return 1
    return 1 if refuses_worktree(args, env) else None


def run_setup(args: argparse.Namespace, env: Env, prompts: Prompts | None = None, *, interactive: bool) -> int:
    logger = Logger(dry_run=False)
    refusal = _refusal(args, env, logger, interactive=interactive)
    if refusal is not None:
        return refusal
    before, uploaded = _snapshot(env.home), []
    outcome = _until_stopped(_tooling(logger, env), prompts or Prompts(), env, KeyEvents(uploaded=uploaded.append))
    applied = isinstance(outcome, Answers)
    code = _apply_exit_code(logger, env, outcome) if applied else outcome
    if applied and code == 0:
        _show_next_steps(logger, outcome, env.home)
    else:
        on_github = {f"~/.ssh/{key.name} on GitHub": True for key in uploaded}
        _report_stop(logger, before, {**_snapshot(env.home), **on_github}, applied=applied)
    return code
