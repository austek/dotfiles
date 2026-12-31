"""The questions of `dfctl setup` apart from the SSH key: preset, overlay, identity, signing, Remote Control, secrets."""
from __future__ import annotations

import os
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

from dotfiles_setup import foothold, overlay, overlay_clone, presets, secrets_file
from dotfiles_setup.github_profile import Account, suggested_identity
from dotfiles_setup.identity import (
    CurrentSigning,
    Identity,
    Signing,
    read_identity,
    read_signing,
)
from dotfiles_setup.log import Logger
from dotfiles_setup.result import Ok
from dotfiles_setup.setup_prompts import Option, Prompts, choose, text, yes_no
from dotfiles_setup.setup_ssh import only_key, other_key
from dotfiles_setup.tooling import Tooling

type ChangeKey = Callable[[Path | None], Path | None]

PREFERRED_PRESET = "personal"
GITHUB_TOKEN, CLAUDE_API_KEY = "GITHUB_TOKEN", "CLAUDE_API_KEY"
SECRETS = ((GITHUB_TOKEN, "GitHub token"), (CLAUDE_API_KEY, "Anthropic API key"))
_SSH_SCHEME = r"(?:ssh|git\+ssh|ssh\+git)://"
_LOCAL_PATH = r"file:///|/(?!/)|\.{1,2}/"
_PLAIN_AT_SIGN = "|".join((
    rf"{_SSH_SCHEME}[^/:@\s]+@",
    rf"{_SSH_SCHEME}[^/:@\s]+(?::\d+)?/",
    r"[^/:@\s]+@(?:\[[^\]\s]+\]|[^/:@\s]+):",
    _LOCAL_PATH,
))
_UNSAFE_ADDRESS = re.compile(
    rf"-|(?![a-z+]+://).*://|[\w+.-]+::|(?!{_LOCAL_PATH}).*[?#]|(?!{_PLAIN_AT_SIGN}).*@", re.IGNORECASE,
)
_OVERLAY_HELP = """Overlay: a private git repo with your own settings. Give its git address, or a local folder that is a git repo:
  git@github.com:you/dotfiles-overlay.git
  https://github.com/you/dotfiles-overlay.git
  ~/dotfiles-overlay"""
_KEY_REFUSED = "Permission denied ("
_NO_ACCESS = "ERROR: Repository not found"
_SSH_VERBOSE = ("debug1:", "OpenSSH_", "Authenticated to ", "Transferred: ", "Bytes per second: ")


def _preset_option(presets_dir: Path, name: str) -> Option:
    match presets.load_preset(presets_dir, name):
        case Ok(value=preset):
            return Option(name, preset.description)
        case _:
            return Option(name, "")


def ask_preset(p: Prompts, logger: Logger, presets_dir: Path, saved: str | None) -> str:
    names = sorted(presets.preset_names(presets_dir))
    default = next((name for name in (saved, PREFERRED_PRESET) if name in names), names[0])
    return choose(p, logger, "Preset", [_preset_option(presets_dir, name) for name in names], default)


def _overlay_destination() -> Path:
    override = os.environ.get(overlay.OVERLAY_ROOT_VARIABLE)
    return Path(override) if override else overlay.DEFAULT_OVERLAY_ROOT


def _clone_error(result: overlay_clone.CloneResult) -> str:
    lines = [line for line in result.stdout.splitlines() if line.strip() and not line.startswith(_SSH_VERBOSE)]
    return "\n".join(lines) or f"git exited with code {result.returncode}"


@dataclass(frozen=True)
class Access:
    """The key and the overlay in use. The key can differ from the first pick when that one could not clone."""

    public_key: Path | None
    overlay_root: Path | None


def _clone(t: Tooling, address: str, public_key: Path | None) -> overlay_clone.CloneResult:
    dest = _overlay_destination()
    t.logger.say(f"Cloning now to {dest}.")
    ssh_options = ("-v", *only_key(public_key)) if public_key else ()
    result = overlay_clone.clone_overlay(address, dest, run=t.run, ssh_options=ssh_options)
    other = other_key(result.stdout, public_key) if public_key else None
    if other is not None:
        t.logger.warn(f"The connection used {other}.")
    if not result.succeeded:
        t.logger.warn(f"The clone failed: {_clone_error(result)}")
    return result


def _wants_another_key(t: Tooling, p: Prompts, result: overlay_clone.CloneResult) -> bool:
    refused = _KEY_REFUSED in result.stdout
    if result.succeeded or not (refused or _NO_ACCESS in result.stdout):
        return False
    t.logger.say("The server refused the SSH key. Add the key there, or pick another one." if refused else
                 "The address is wrong, or the account of the SSH key has no access to the repo.")
    return yes_no(p, "Go back to the SSH key, then try this address again?", default=refused)


def _clone_with_any_key(t: Tooling, p: Prompts, address: str, public_key: Path | None, change_key: ChangeKey) -> Access:
    while True:
        result = _clone(t, address, public_key)
        if not _wants_another_key(t, p, result):
            return Access(public_key, _overlay_destination() if result.succeeded else None)
        public_key = change_key(public_key)


def _is_safe(logger: Logger, address: str) -> bool:
    safe = _UNSAFE_ADDRESS.match(address) is None
    if not safe:
        logger.warn("That address starts with '-', has text before the URL, or can hold a password or token. "
                    "Use an SSH address or a plain URL.")
    return safe


def ask_overlay(t: Tooling, p: Prompts, public_key: Path | None, change_key: ChangeKey) -> Access:
    """Returns an overlay that is already present without a question, else clones one when the user gives an address.

    `change_key` gets the failed key and asks for another."""
    found = overlay.find_overlay_root()
    if found is not None:
        t.logger.say(f"Overlay: {found}")
        return Access(public_key, found)
    t.logger.say(_OVERLAY_HELP)
    access = Access(public_key, None)
    while access.overlay_root is None:
        address = _expand_home(t.home, text(p, "Git address or folder of your private overlay repo (Enter for none)"))
        if not address:
            break
        if _is_safe(t.logger, address):
            access = _clone_with_any_key(t, p, address, access.public_key, change_key)
    return access


def _default_identity(t: Tooling, path: Path, account: Account | None) -> Identity:
    """The values in the file; the GitHub account fills the missing ones."""
    current = read_identity(t, path)
    if account is None or (current.name and current.email):
        return current
    suggested = suggested_identity(t, account)
    return Identity(current.name or suggested.name, current.email or suggested.email)


def ask_identity(t: Tooling, p: Prompts, path: Path, account: Account | None = None) -> Identity | None:
    """None when the name or the email stays blank. The GitHub `account` supplies missing defaults."""
    default = _default_identity(t, path, account)
    answer = Identity(text(p, "Git name", default.name), text(p, "Git email", default.email))
    return answer if answer.name and answer.email else None


def _expand_home(home: Path, path: str) -> str:
    return f"{home}/{path[2:]}" if path.startswith("~/") else path


def _private_file(home: Path, key: str) -> str:
    return _expand_home(home, key).removesuffix(".pub")


def _declined(current: CurrentSigning) -> Signing:
    if current.off or current.tags_only:
        return Signing.KEEP
    return Signing.COMMITS_OFF if current.only_tags_set else Signing.OFF


def _offer_key(p: Prompts, public_key: Path, current: CurrentSigning, same: bool) -> Path | Signing:
    if not yes_no(p, f"Sign commits with {public_key}?", default=not (current.off or current.tags_only)):
        return _declined(current)
    return Signing.KEEP if same and current.commits_with_ssh else public_key


def ask_signing(t: Tooling, p: Prompts, path: Path, public_key: Path | None) -> Path | Signing:
    current = read_signing(t, path)
    if public_key is None:
        return Signing.KEEP if current.key or current.on or current.off else Signing.OFF
    same = _private_file(t.home, current.key) == _private_file(t.home, str(public_key))
    if current.off or same or not (current.key or current.on):
        return _offer_key(p, public_key, current, same)
    replaces = yes_no(p, f"Replace the current signing key {current.key or '(chosen by git)'}?", default=False)
    return public_key if replaces else Signing.KEEP


def ask_remote_control(p: Prompts, saved: object, installed: bool) -> bool:
    default = foothold.wants_remote_control(None, saved, installed)
    return yes_no(p, "Run a Claude Remote Control session at boot?", default=default)


def _ask_secret(p: Prompts, logger: Logger, path: Path, name: str, title: str) -> str | None:
    saved = secrets_file.has_secret(path, name)
    label = f"{title}, saved as {name} (hidden; Enter {'keeps the saved value' if saved else 'skips'}): "
    while value := p.hidden(label).strip():
        if secrets_file.is_valid(value):
            replaces = not saved or yes_no(p, f"Replace the saved {name}?", default=False)
            return value if replaces else None
        logger.say("Use only letters, digits, '.', '_' and '-'.")
    return None


def _ask_secrets(p: Prompts, logger: Logger, path: Path) -> Iterator[tuple[str, str]]:
    for name, title in SECRETS:
        value = _ask_secret(p, logger, path, name, title)
        if value is not None:
            yield name, value


def ask_secrets(p: Prompts, logger: Logger, path: Path) -> tuple[tuple[str, str], ...]:
    """The `(name, value)` pairs to save; no value is shown or logged."""
    logger.say("Note: gh uses a saved GITHUB_TOKEN in place of its own login.")
    return tuple(_ask_secrets(p, logger, path))
