"""Removes the tools `packages/uninstall.txt` names, through a fixed registry of tested actions; the file never names a command or path."""
from __future__ import annotations

import json
import os
import shutil
import stat
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from dotfiles_setup.release_installers import tool_cache_dir, user_bin_dir
from dotfiles_setup.result import Err, Ok, Result
from dotfiles_setup.tooling import Tooling

BASE_FILE = Path("packages") / "uninstall.txt"
EXTRAS_FILE = Path("packages") / "uninstall_extra.txt"
SYSTEM_ROOT = Path("/")
APPLICATIONS_DIR = "usr/share/applications"
ICON_THEME = "usr/share/icons/hicolor"
ICON_DIR = f"{ICON_THEME}/512x512/apps"
# Bounds what the root `rm -rf` may delete: only direct children of these.
SYSTEM_PARENTS = ("opt", "usr/local/bin", APPLICATIONS_DIR, ICON_DIR)


@dataclass(frozen=True)
class UvTool:
    name: str


@dataclass(frozen=True)
class PipxTool:
    name: str


@dataclass(frozen=True)
class ClaudeMcp:
    name: str


@dataclass(frozen=True)
class HomePath:
    relative: str

    def __post_init__(self) -> None:
        path = PurePosixPath(self.relative)
        if not path.parts or path.is_absolute() or ".." in path.parts:
            raise ValueError(f"HomePath needs a non-empty relative path without '..': {self.relative!r}")


@dataclass(frozen=True)
class StaleLink:
    """A symlink under `$HOME` whose target is gone, such as the stow link of a file the repo deleted."""

    link: HomePath


def _require_bare_name(kind: str, name: str) -> None:
    if not name or PurePosixPath(name).name != name or name in (".", ".."):
        raise ValueError(f"{kind} needs a bare file name: {name!r}")


@dataclass(frozen=True)
class UserBinary:
    name: str

    def __post_init__(self) -> None:
        _require_bare_name("UserBinary", self.name)


@dataclass(frozen=True)
class CacheDir:
    """The download cache the release installers keep for `tool`."""

    tool: str

    def __post_init__(self) -> None:
        _require_bare_name("CacheDir", self.tool)


@dataclass(frozen=True)
class SystemPath:
    """A direct child of one of `SYSTEM_PARENTS` under `SYSTEM_ROOT`, removed as root."""

    relative: str

    def __post_init__(self) -> None:
        path = PurePosixPath(self.relative)
        if str(path.parent) not in SYSTEM_PARENTS or path.name in ("", ".."):
            raise ValueError(f"SystemPath needs a direct child of {SYSTEM_PARENTS}: {self.relative!r}")


@dataclass(frozen=True)
class MarkedInstall:
    """An install directory and the files that count as its own only while that directory exists."""

    directory: SystemPath
    files: tuple[SystemPath, ...]


type Action = UvTool | PipxTool | ClaudeMcp | HomePath | StaleLink | UserBinary | CacheDir | SystemPath | MarkedInstall

REGISTRY: dict[str, tuple[Action, ...]] = {
    "serena": (UvTool("serena-agent"), PipxTool("serena-agent"), ClaudeMcp("serena"), HomePath(".serena")),
    "grafana": (ClaudeMcp("grafana"), UserBinary("mcp-grafana")),
    "cozempic": (
        UvTool("cozempic"), PipxTool("cozempic"), HomePath(".cozempic"), HomePath(".claude/cozempic-metrics"),
        HomePath(".claude/cozempic-sessions.json"), HomePath(".claude/cozempic-sessions.json.lock"),
        HomePath(".claude/cozempic-active-sessions.json"), HomePath(".claude/cozempic-active-sessions.json.lock"),
        HomePath(".claude/.cozempic-init.lock"),
    ),
    "antigravity": (
        SystemPath("opt/antigravity-ide"), SystemPath("opt/antigravity-ide.staging"), SystemPath("opt/antigravity-ide.old"),
        SystemPath("usr/local/bin/antigravity-ide"), SystemPath(f"{APPLICATIONS_DIR}/antigravity-ide.desktop"),
        SystemPath(f"{ICON_DIR}/antigravity-ide.png"),
        MarkedInstall(SystemPath("opt/antigravity"), (
            SystemPath("usr/local/bin/antigravity"), SystemPath(f"{APPLICATIONS_DIR}/antigravity.desktop"),
            SystemPath(f"{ICON_DIR}/antigravity.png"),
        )),
        CacheDir("antigravity-ide"),
    ),
    "deprecated-commands": tuple(StaleLink(HomePath(relative)) for relative in (
        ".config/zsh/functions/claude-account",
        ".config/zsh/completions/_dotfiles-backup",
        ".local/share/bash-completion/completions/dotfiles-backup",
        ".oh-my-zsh/custom/completions/_claude-account",
    )),
}


def parse(text: str) -> tuple[str, ...]:
    lines = (line.strip() for line in text.splitlines())
    return tuple(dict.fromkeys(line for line in lines if line and not line.startswith("#")))


def _read(path: Path) -> Result[tuple[str, ...]]:
    if not path.exists():
        return Ok(())
    try:
        return Ok(parse(path.read_text(encoding="utf-8")))
    except (OSError, UnicodeError) as exc:
        return Err(f"Cannot read {path}: {exc}")


def load(dotfiles_dir: Path, overlay_root: Path | None) -> Result[tuple[str, ...]]:
    """The base list followed by the overlay's extras, first duplicate kept; a missing file is empty."""
    extras = Ok(()) if overlay_root is None else _read(overlay_root / EXTRAS_FILE)
    return _read(dotfiles_dir / BASE_FILE).and_then(
        lambda base: extras.map(lambda more: tuple(dict.fromkeys([*base, *more])))
    )


def unknown(names: Sequence[str]) -> tuple[str, ...]:
    return tuple(name for name in names if name not in REGISTRY)


def _listed_names(t: Tooling, argv: list[str]) -> set[str]:
    listing = t.run(argv, capture_output=True, text=True).stdout or ""
    return {line.split()[0] for line in listing.splitlines() if line and not line.startswith(("-", " "))}


def _mcp_names(home: Path) -> set[str]:
    """Reads `~/.claude.json` instead of asking `claude mcp get`, which health-checks the server by starting it."""
    try:
        data = json.loads((home / ".claude.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    return set(servers) if isinstance(servers, dict) else set()


def is_present(t: Tooling, action: Action) -> bool:
    match action:
        case UvTool(name=name):
            return name in _listed_names(t, ["uv", "tool", "list"])
        case PipxTool(name=name):
            return name in _listed_names(t, ["pipx", "list", "--short"])
        case ClaudeMcp(name=name):
            return name in _mcp_names(t.home)
        case HomePath(relative=relative):
            path = t.home / relative
            return path.exists() or path.is_symlink()
        case StaleLink(link=link):
            return _dangles(t.home / link.relative)
        case UserBinary(name=name):
            path = user_bin_dir(t) / name
            return path.exists() or path.is_symlink()
        case CacheDir(tool=tool):
            path = tool_cache_dir(t, tool)
            return path.exists() or path.is_symlink()
        case SystemPath(relative=relative):
            path = SYSTEM_ROOT / relative
            return path.exists() or path.is_symlink()
        case MarkedInstall(directory=directory):
            return (SYSTEM_ROOT / directory.relative).is_dir()


def pending(t: Tooling, names: Sequence[str]) -> tuple[str, ...]:
    """The registered names with at least one action whose target is still there. Read-only."""
    return tuple(name for name in names if any(is_present(t, a) for a in REGISTRY.get(name, ())))


def needs_root(t: Tooling, name: str) -> bool:
    """True while a root-owned target of `name` is still there. Read-only."""
    return any(isinstance(a, SystemPath | MarkedInstall) and is_present(t, a) for a in REGISTRY.get(name, ()))


def _remove_path(home: Path, path: Path) -> bool:
    """Deletes a file, a symlink (never its target) or a directory tree; refuses a path whose parent resolves outside `home` (the cache root for a `CacheDir`), so a symlinked parent cannot redirect the delete; False when the delete fails."""
    if not path.parent.resolve().is_relative_to(home.resolve()):
        return False
    try:
        path.unlink() if path.is_symlink() or path.is_file() else shutil.rmtree(path)
    except OSError:
        return False
    return True


def _dangles(path: Path) -> bool:
    """True only for a symlink whose target is gone; a target that cannot be checked counts as live."""
    try:
        return path.is_symlink() and not path.exists()
    except OSError:
        return False


def _unlink_stale(home: Path, path: Path) -> bool:
    """Removes `path` only when it is a dangling symlink and its parent resolves under `home`.

    Returns False when refused, when the removal fails, or when a live object moved aside cannot be restored (it
    then stays in a `.<name>.dfctl-stale-*` directory beside `path`); True otherwise, including when `path` is absent.
    The path is first moved into a new private directory, so a file that replaces the link after the check is kept."""
    if not path.parent.resolve().is_relative_to(home.resolve()):
        return False
    if not _dangles(path):
        return True
    try:
        held_dir = Path(tempfile.mkdtemp(dir=path.parent, prefix=f".{path.name}.dfctl-stale-"))
    except OSError:
        return False
    held = held_dir / path.name
    try:
        os.rename(path, held)
    except FileNotFoundError:
        return _cleared(held_dir)
    except OSError:
        _cleared(held_dir)
        return False
    if _dangles(held):
        return _unlinked(held) and _cleared(held_dir)
    return _put_back(held, path) and _cleared(held_dir)


def _unlinked(path: Path) -> bool:
    try:
        path.unlink()
    except OSError:
        return False
    return True


def _cleared(held_dir: Path) -> bool:
    try:
        held_dir.rmdir()
    except OSError:
        return False
    return True


def _put_back(held: Path, path: Path) -> bool:
    """Restores `held` to `path` without replacing anything that now holds `path`; False leaves it at `held`."""
    try:
        if stat.S_ISDIR(held.lstat().st_mode):
            if path.exists() or path.is_symlink():
                return False
            os.rename(held, path)
        else:
            os.link(held, path, follow_symlinks=False)
            held.unlink()
    except OSError:
        return False
    return True


def _cache_refresh(parent: str) -> list[str] | None:
    if parent == APPLICATIONS_DIR:
        return ["sudo", "update-desktop-database", str(SYSTEM_ROOT / APPLICATIONS_DIR)]
    if parent == ICON_DIR:
        return ["sudo", "gtk-update-icon-cache", "-f", "-t", str(SYSTEM_ROOT / ICON_THEME)]
    return None


def _refresh_desktop_caches(t: Tooling, parent: str) -> None:
    argv = _cache_refresh(parent)
    if argv and t.run(argv).returncode != 0:
        t.logger.warn(f"{argv[1]} failed; menus may list the removed entry until the cache is next rebuilt.")


def _remove_system_path(t: Tooling, relative: str) -> bool:
    """`rm -rf` as root; refuses a parent that a symlink redirects; False when refused or the delete fails."""
    parent = str(PurePosixPath(relative).parent)
    path = SYSTEM_ROOT / relative
    if path.parent.resolve() != SYSTEM_ROOT.resolve() / parent:
        return False
    if t.run(["sudo", "rm", "-rf", "--", str(path)]).returncode != 0:
        return False
    _refresh_desktop_caches(t, parent)
    return True


def _remove_marked(t: Tooling, install: MarkedInstall) -> bool:
    present = [f.relative for f in install.files if is_present(t, f)]
    failed = [relative for relative in present if not _remove_system_path(t, relative)]
    # The directory goes last: the files count only while it exists, so a failed file stays pending.
    return not failed and _remove_system_path(t, install.directory.relative)


def remove_action(t: Tooling, action: Action) -> bool:
    match action:
        case UvTool(name=name):
            return t.run(["uv", "tool", "uninstall", name], capture_output=True).returncode == 0
        case PipxTool(name=name):
            return t.run(["pipx", "uninstall", name], capture_output=True).returncode == 0
        case ClaudeMcp(name=name):
            main_config = {key: value for key, value in os.environ.items() if key != "CLAUDE_CONFIG_DIR"}
            return t.run(["claude", "mcp", "remove", name, "--scope", "user"], capture_output=True, env=main_config).returncode == 0
        case HomePath(relative=relative):
            return _remove_path(t.home, t.home / relative)
        case StaleLink(link=link):
            return _unlink_stale(t.home, t.home / link.relative)
        case UserBinary(name=name):
            return _remove_path(t.home, user_bin_dir(t) / name)
        case CacheDir(tool=tool):
            path = tool_cache_dir(t, tool)
            return _remove_path(path.parent.parent, path)
        case SystemPath(relative=relative):
            return _remove_system_path(t, relative)
        case MarkedInstall():
            return _remove_marked(t, action)


def remove(t: Tooling, name: str) -> bool:
    """Runs every present action of a registered name, all of them even after a failure; False if any failed or the name is unknown."""
    actions = REGISTRY.get(name)
    if actions is None:
        return False
    succeeded = True
    for action in actions:
        if is_present(t, action):
            succeeded = remove_action(t, action) and succeeded
    return succeeded
