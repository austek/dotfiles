"""Drops zsh's completion dump when the completion files change, so a renamed or added completer takes effect.

compinit rebuilds its dump only when the number of completion files changes, so a rename that keeps the
count equal leaves the old registrations in place.
"""
from __future__ import annotations

import fnmatch
import hashlib
import os
from pathlib import Path

from dotfiles_setup.tooling import Tooling, dry_run_all

# The fpath directories ~/.zshrc and oh-my-zsh have set up by the time compinit runs.
COMPLETION_DIRS = (".config/zsh/completions", ".oh-my-zsh/custom/completions")
FINGERPRINT_FILE = ".local/state/dotfiles/zsh-completions.sha256"
DUMP_GLOB = ".zcompdump*"


def dump_dirs(home: Path) -> tuple[Path, ...]:
    """The directories that can hold completion dumps: `~`, `~/.oh-my-zsh/cache` and `${XDG_CACHE_HOME:-~/.cache}/oh-my-zsh`.

    ~/.zshrc leaves ZSH_CACHE_DIR unset, so oh-my-zsh uses the second, or the third when the second is not writable.
    """
    cache = Path(os.environ.get("XDG_CACHE_HOME") or home / ".cache")
    return home, home / ".oh-my-zsh" / "cache", cache / "oh-my-zsh"


def _header(path: Path) -> str:
    try:
        with path.open(encoding="utf-8", errors="replace") as handle:
            return handle.readline().strip()
    except OSError:
        return ""


def fingerprint(home: Path) -> str:
    """Hashes the dump directories, and the name and first line (normally the #compdef header) of every completer.

    A new or moved dump directory changes the hash, so machines that recorded an earlier one clear the dumps once.
    """
    digest = hashlib.sha256("\0".join(map(str, dump_dirs(home))).encode())
    for directory in COMPLETION_DIRS:
        for path in sorted((home / directory).glob("_*")):
            digest.update(f"{directory}/{path.name}\0{_header(path)}\0".encode())
    return digest.hexdigest()


def _remembered(store: Path) -> str:
    try:
        return store.read_text().strip()
    except (OSError, UnicodeDecodeError):
        return ""


def pending(home: Path) -> bool:
    """True when the completers changed since the fingerprint was recorded, or none was."""
    return _remembered(home / FINGERPRINT_FILE) != fingerprint(home)


def _dumps_in(directory: Path) -> list[Path]:
    """Dump files in `directory`; empty when it does not exist. Raises OSError when it cannot be listed."""
    try:
        return [path for path in directory.iterdir() if fnmatch.fnmatchcase(path.name, DUMP_GLOB)]
    except (FileNotFoundError, NotADirectoryError):
        return []


def _list_dumps(t: Tooling) -> list[Path] | None:
    """Every dump file, each folder listed once however many paths reach it, or None, with a warning, when one cannot be listed."""
    try:
        folders = dict.fromkeys(directory.resolve() for directory in dump_dirs(t.home))
        return sorted(path for directory in folders for path in _dumps_in(directory))
    except OSError as error:
        t.logger.warn(f"Could not list {error.filename} ({error}); delete its .zcompdump* files by hand so new completions load.")
        return None


def _remove_dumps(t: Tooling) -> int | None:
    """Returns how many dump files it removed, or None after a failure."""
    paths = _list_dumps(t)
    if paths is None:
        return None
    removed = 0
    for path in paths:
        try:
            if not path.is_symlink() and path.is_dir():
                continue
            path.unlink()
        except OSError as error:
            t.logger.warn(f"Could not remove {path} ({error}); delete it by hand so new completions load.")
            return None
        removed += 1
    return removed


def _remember(t: Tooling, store: Path, current: str) -> bool:
    try:
        store.parent.mkdir(parents=True, exist_ok=True)
        store.write_text(current + "\n")
    except OSError as error:
        t.logger.warn(f"Could not record the zsh completion fingerprint in {store} ({error}); the cache is dropped again next run.")
        return False
    return True


def refresh_zsh_completion_cache(t: Tooling) -> None:
    """Removes the zsh and oh-my-zsh completion dumps on the first run and once per change to the completers.

    It never fails the install: a problem only warns.
    """
    store = t.home / FINGERPRINT_FILE
    current = fingerprint(t.home)
    if _remembered(store) == current or dry_run_all(t, "Would remove the zsh completion dumps so zsh rebuilds them"):
        return
    removed = _remove_dumps(t)
    if removed is not None and _remember(t, store, current) and removed:
        t.logger.info("Removed zsh's completion cache; open a new shell to load the new completions.")
