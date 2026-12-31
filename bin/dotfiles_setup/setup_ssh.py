"""The SSH key question of `dfctl setup`: reuse, create or skip a key, then check it against GitHub."""
from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from dotfiles_setup.setup_prompts import Option, Prompts, choose, text, yes_no
from dotfiles_setup.tooling import Tooling

DEFAULT_KEY = "id_ed25519"
CREATE, SKIP, BACK = "create", "skip", "back"
ADD_KEY_URL = "https://github.com/settings/ssh/new"
FINGERPRINTS_URL = (
    "https://docs.github.com/authentication/keeping-your-account-and-data-secure/githubs-ssh-key-fingerprints"
)
_ACCEPTED_KEY = re.compile(r"Server accepts key: (.+) \S+ SHA256:")
_PRIVATE_KEY = re.compile(rb"-----BEGIN ([A-Z]+ )?PRIVATE KEY-----")
_PUBLIC_KEY = re.compile(rb"(ssh|ecdsa|sk)-[\w@.-]+ [A-Za-z0-9+/]+=*([ \t][^\r\n]*)?[\r\n]*")
_PREFERRED = (f"{DEFAULT_KEY}.pub", "id_ecdsa.pub", "id_rsa.pub")
_ACCOUNT = re.compile(r"^Hi ([A-Za-z0-9_-]+)!", re.MULTILINE)


@dataclass(frozen=True)
class KeyEvents:
    """`uploaded` gets each key that `gh` added to GitHub.

    `checked` gets the key of each GitHub check and the login of its account. The login is None when the check failed
    or the key is a deploy key."""

    uploaded: Callable[[Path], None] = lambda _key: None
    checked: Callable[[Path, str | None], None] = lambda _key, _login: None


_NO_EVENTS = KeyEvents()


def _rank(public_key: Path) -> tuple[int, str]:
    name = public_key.name
    return (_PREFERRED.index(name) if name in _PREFERRED else len(_PREFERRED), name)


def usable_keys(home: Path) -> tuple[Path, ...]:
    """Public keys whose private file exists, best first."""
    found = (key for key in (home / ".ssh").glob("*.pub") if key.is_file() and key.with_suffix("").is_file())
    return tuple(sorted(filter(_is_public_key, found), key=_rank))


def _is_public_key(path: Path) -> bool:
    """The file holds one public key line and nothing else, so it is safe to show and upload."""
    try:
        return _PUBLIC_KEY.fullmatch(path.read_bytes()) is not None
    except OSError:
        return False


def _is_private_key(path: Path) -> bool:
    try:
        if not path.is_file():
            return False
        with path.open("rb") as file:
            return _PRIVATE_KEY.match(file.readline(100)) is not None
    except OSError:
        return False


def _public_file(private: Path) -> Path:
    return private.with_name(f"{private.name}.pub")


def _lone_private_keys(home: Path) -> tuple[Path, ...]:
    """Private keys without a public file, best first."""
    return tuple(key for key in _private_keys(home) if not os.path.lexists(_public_file(key)))


def _private_keys(home: Path) -> tuple[Path, ...]:
    """Best first. Leaves out `*.pub`: such a name is taken for a public key."""
    files = (path for path in (home / ".ssh").glob("*") if path.suffix != ".pub")
    return tuple(sorted(filter(_is_private_key, files), key=lambda path: _rank(_public_file(path))))


def _bad_public_files(home: Path) -> tuple[Path, ...]:
    """Files that keep a private key out of the list, because they are in the place of its public file."""
    public_files, usable = map(_public_file, _private_keys(home)), usable_keys(home)
    return tuple(path for path in public_files if os.path.lexists(path) and path not in usable)


def can_create(home: Path) -> bool:
    key = home / ".ssh" / DEFAULT_KEY
    return not os.path.lexists(key) and not os.path.lexists(key.with_suffix(".pub"))


def local_conf_lines(public_key: Path) -> str | None:
    """The `~/.ssh/local.conf` lines a key needs, or None for the one key the stowed SSH config offers by itself."""
    name = public_key.with_suffix("").name
    path = f'"~/.ssh/{name}"' if " " in name else f"~/.ssh/{name}"
    return None if name == DEFAULT_KEY else f"Host github.com\n    IdentityFile {path}"


def _repair_hint(home: Path) -> str:
    private = home / ".ssh" / DEFAULT_KEY
    blocking = private if os.path.lexists(private) else private.with_suffix(".pub")
    return f"~/.ssh/{blocking.name} is not a usable key. Move ~/.ssh/{blocking.name} away and run dfctl setup again."


def _public_file_hint(public: Path) -> str:
    return (f"~/.ssh/{public.name} does not hold exactly one public key line, so ~/.ssh/{public.stem} is not offered. "
            f"Move ~/.ssh/{public.name} away and run dfctl setup again to create it from the private key.")


def _lone_option(private: Path) -> Option:
    """A key named like an action gets the id `./<name>`, which is the same path inside `~/.ssh`."""
    name = f"./{private.name}" if private.name in (CREATE, SKIP) else private.name
    return Option(name, "use this key and create its .pub file")


def _options(home: Path) -> tuple[Option, ...]:
    reuse = tuple(Option(key.name, "use this key") for key in usable_keys(home))
    create = (Option(CREATE, f"create ~/.ssh/{DEFAULT_KEY}"),) if can_create(home) else ()
    lone = tuple(map(_lone_option, _lone_private_keys(home)))
    return (*reuse, *create, *lone, Option(SKIP, "continue without a key"))


def _create(t: Tooling) -> Path | None:
    key = t.home / ".ssh" / DEFAULT_KEY
    try:
        key.parent.mkdir(mode=0o700, exist_ok=True)
    except OSError as error:
        t.logger.warn(f"Could not create ~/.ssh: {error.strerror}")
        return None
    t.logger.say(f"Creating ~/.ssh/{DEFAULT_KEY} now. ssh-keygen asks for a passphrase.")
    result = t.run(["ssh-keygen", "-t", "ed25519", "-f", str(key)])
    if result.returncode != 0:
        t.logger.warn(f"ssh-keygen failed with exit code {result.returncode}.")
        return None
    return key.with_suffix(".pub")


def _create_public_file(t: Tooling, private: Path) -> Path | None:
    t.logger.say(f"Creating ~/.ssh/{private.name}.pub now. ssh-keygen asks for the passphrase if the key has one.")
    result = t.run(["ssh-keygen", "-y", "-f", str(private)], stdout=subprocess.PIPE)
    if result.returncode != 0:
        t.logger.warn(f"Could not read the public key of ~/.ssh/{private.name}.")
        return None
    public_key = _public_file(private)
    with public_key.open("xb") as file:
        file.write(result.stdout)
    return public_key


def _public_key(t: Tooling, answer: str) -> Path | None:
    if answer == CREATE:
        return _create(t)
    key = t.home / ".ssh" / answer
    return key if key.suffix == ".pub" else _create_public_file(t, key)


def only_key(public_key: Path) -> tuple[str, ...]:
    """The ssh options that try this key first. An agent or a shared connection could log in with another key."""
    return (
        "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none", "-o", "ControlPath=none",
        # `other_key` reads SHA256 fingerprints, and the user's config can select MD5.
        "-o", "FingerprintHash=sha256",
        "-i", str(public_key.with_suffix("")),
    )


def other_key(message: str, public_key: Path) -> str | None:
    """Names the key that `ssh -v` logged in with when it is not this one. ssh also offers the keys its config names."""
    accepted, private = _ACCEPTED_KEY.findall(message), public_key.with_suffix("")
    if not accepted or accepted[-1] == str(private):
        return None
    return f"~/.ssh/{Path(accepted[-1]).name}, not ~/.ssh/{private.name}"


def _refusal(message: str, public_key: Path) -> str | None:
    """Why the check failed, or None."""
    if "successfully authenticated" not in message:
        return message.splitlines()[-1] if message else "ssh gave no message"
    other = other_key(message, public_key)
    return None if other is None else f"GitHub accepted {other}"


def _account(message: str) -> str | None:
    """None for a deploy key, which GitHub greets with a repo name."""
    account = _ACCOUNT.search(message)
    return None if account is None else account[1]


def _accepted(t: Tooling, public_key: Path, events: KeyEvents) -> bool:
    """GitHub offers no shell, so ssh exits 1 even when it accepts the key; only the message tells."""
    argv = ["ssh", "-v", "-T", "-o", "ConnectTimeout=10", *only_key(public_key), "git@github.com"]
    message = (t.run(argv, stderr=subprocess.PIPE, text=True, errors="replace").stderr or "").strip()
    refusal = _refusal(message, public_key)
    events.checked(public_key, _account(message) if refusal is None else None)
    if refusal is None:
        t.logger.say("GitHub accepts the key.")
    else:
        t.logger.warn(f"The GitHub check failed: {refusal}")
    return refusal is None


def _offer_upload(t: Tooling, p: Prompts, public_key: Path, events: KeyEvents) -> None:
    if shutil.which("gh") is None or not yes_no(p, "Upload it with gh now?", default=False):
        return
    t.logger.say("Uploading now.")
    argv = ["gh", "ssh-key", "add", str(public_key), "--title", socket.gethostname()]
    result = t.run(argv, stderr=subprocess.PIPE, text=True, errors="replace")
    message = (result.stderr or "").strip()
    if message:
        t.logger.say(message)
    if result.returncode != 0:
        t.logger.warn("The upload failed. Add the key by hand.")
    elif "already exists" not in message:
        events.uploaded(public_key)


def _tested(t: Tooling, p: Prompts, public_key: Path, events: KeyEvents) -> bool:
    """False when the user wants another key."""
    label = f"Press Enter to test the connection, or type {BACK} to pick another key, or {SKIP}"
    while (answer := text(p, label).lower()) not in (BACK, SKIP):
        if _accepted(t, public_key, events):
            return True
    return answer == SKIP


def _register(t: Tooling, p: Prompts, public_key: Path, events: KeyEvents) -> bool:
    """False when the user wants another key."""
    key = public_key.read_text(errors="replace").strip()
    t.logger.highlight(f"Add this public key at {ADD_KEY_URL}:\n{key}")
    t.logger.say('Add it a second time with the type "Signing Key" to make GitHub show your commits as Verified.')
    t.logger.say("If you skip before GitHub has this key, a private overlay on GitHub cannot be cloned with it.")
    _offer_upload(t, p, public_key, events)
    return _tested(t, p, public_key, events)


def _connect(t: Tooling, p: Prompts, public_key: Path, events: KeyEvents, *, created: bool) -> bool:
    """False when the user wants another key."""
    lines = local_conf_lines(public_key)
    if lines is not None:
        t.logger.warn(f"The SSH config that apply installs offers only ~/.ssh/{DEFAULT_KEY}. "
                      f"To use this key after apply, put these lines in ~/.ssh/local.conf:\n{lines}")
    t.logger.say(f"SSH may ask you to trust github.com. Compare the fingerprint with {FINGERPRINTS_URL}")
    if not created and _accepted(t, public_key, events):
        return True
    return _register(t, p, public_key, events)


def _choose_key(t: Tooling, p: Prompts, saved: str | None) -> str:
    options, bad = _options(t.home), _bad_public_files(t.home)
    for public in bad:
        t.logger.warn(_public_file_hint(public))
    if options[0].key == SKIP and not bad:
        t.logger.warn(_repair_hint(t.home))
    default = saved if saved in {option.key for option in options} else options[0].key
    return choose(p, t.logger, "SSH key", options, default)


def ask_key(t: Tooling, p: Prompts, saved: str | None = None, events: KeyEvents = _NO_EVENTS) -> Path | None:
    """The public key to use, or None. Creates a key or a missing `.pub` file only when the user picks it.

    `saved` is the default while it is still an option."""
    while True:
        answer = _choose_key(t, p, saved)
        if answer == SKIP:
            return None
        public_key = _public_key(t, answer)
        if public_key is not None and _connect(t, p, public_key, events, created=answer == CREATE):
            return public_key
