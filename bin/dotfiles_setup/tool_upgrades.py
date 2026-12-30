"""Each tool's own updater, run by `--upgrade`. Failed commands and `UPGRADE_ERRORS` are logged, not raised."""
from __future__ import annotations

import shutil
from collections.abc import Callable, Collection
from pathlib import Path

from dotfiles_setup import claude_tools, post_apt_installers
from dotfiles_setup.deb_helpers import _is_older
from dotfiles_setup.release_installers import (
    UPGRADE_ERRORS,
    is_executable,
    user_bin_dir,
)
from dotfiles_setup.release_versions import probe_version
from dotfiles_setup.tooling import Tooling, dry_run_all
from dotfiles_setup.vendor_installers import run_vendor_script

CAVEMAN_PACKAGE = claude_tools.CAVEMAN_INSTALL[-1]
CAVEMAN_UPDATE = [*claude_tools.CAVEMAN_INSTALL[:-1], f"{CAVEMAN_PACKAGE}@latest"]
SDKMAN_UPDATE = 'export SDKMAN_DIR="$1"; . "$1/bin/sdkman-init.sh"; sdk selfupdate'


def _update(t: Tooling, name: str, argv: list[str], env: dict[str, str] | None = None) -> bool:
    if dry_run_all(t, f"Would update {name}."):
        return False
    t.logger.info(f"Updating {name}...")
    if t.run(argv, env=env).returncode == 0:
        return True
    t.logger.error(f"Failed to update {name}. Run it manually: {' '.join(argv)}")
    return False


def _update_coderabbit(t: Tooling) -> None:
    binary = shutil.which("coderabbit")
    if not binary:
        return
    if Path(binary) != user_bin_dir(t) / "coderabbit":
        t.logger.info(f"coderabbit is installed outside ~/.local/bin ({binary}). Leaving it.")
        return
    _update(t, "CodeRabbit CLI", [binary, "update"])


def _update_ruff(t: Tooling) -> None:
    binary = shutil.which("ruff")
    if not binary:
        return
    real = Path(binary).resolve()
    home_path = str(real) if real.is_relative_to(t.home.resolve()) else ""
    if "/pipx/venvs/ruff/" in home_path and shutil.which("pipx"):
        _update(t, "ruff", ["pipx", "upgrade", "--quiet", "ruff"])
    elif "/uv/tools/ruff/" in home_path and shutil.which("uv"):
        _update(t, "ruff", ["uv", "tool", "upgrade", "ruff"])
    else:
        t.logger.info(f"ruff at {binary} was not installed by pipx or uv under your home folder. Leaving it.")


def _update_auditr(t: Tooling) -> None:
    binary = shutil.which("auditr")
    if not binary:
        return
    real = Path(binary).resolve()
    if "/pipx/venvs/auditr/" not in str(real) or not real.is_relative_to(t.home.resolve()):
        t.logger.info(f"auditr at {binary} was not installed by your own pipx. Leaving it.")
    elif not shutil.which("pipx"):
        t.logger.warn("pipx was not found, so auditr cannot be upgraded.")
    else:
        _move_auditr_to_pin(t, binary)


def _move_auditr_to_pin(t: Tooling, binary: str) -> None:
    installed = probe_version(t, "auditr", Path(binary))
    pin = post_apt_installers.AUDITR_VERSION
    if installed is None:
        t.logger.warn("Could not read the installed auditr version. Skipping upgrade.")
        return
    older = _is_older(t, installed, pin)
    if older is None:
        t.logger.warn(f"Could not compare auditr v{installed} with the pinned v{pin}. Skipping upgrade.")
    elif older and not dry_run_all(t, f"Would upgrade auditr to {pin}."):
        post_apt_installers._pipx_install_auditr(t, "--force")


def _update_cargo_audit(t: Tooling) -> None:
    """`cargo install` rebuilds only when crates.io has a newer version."""
    if not is_executable(user_bin_dir(t) / "cargo-audit") or dry_run_all(t, "Would update cargo-audit."):
        return
    cargo = post_apt_installers._cargo_for_crates(t)
    root = str(user_bin_dir(t).parent)
    args = ("install", "--locked", "--quiet", "--root", root, "cargo-audit")
    if cargo is None or not post_apt_installers._run_cargo(t, cargo, *args):
        t.logger.error(f"Failed to update cargo-audit. Run it manually: cargo {' '.join(args)}")


def _update_rust(t: Tooling) -> None:
    """Updates the stable toolchain and its components. Skips when no stable components are listed, because `rustup update` installs a missing toolchain."""
    rustup = str(t.home / ".cargo/bin/rustup")
    if is_executable(Path(rustup)) and post_apt_installers._stable_components(t, rustup) is not None:
        _update(t, "the stable Rust toolchain", [rustup, "update", "stable", "--no-self-update"])


def _update_sdkman(t: Tooling) -> None:
    root = t.home / ".sdkman"
    if (root / "bin/sdkman-init.sh").is_file():
        _update(t, "SDKMAN", ["bash", "-c", SDKMAN_UPDATE, "bash", str(root)])


def _update_rtk(t: Tooling) -> None:
    binary = shutil.which("rtk")
    if not binary:
        return
    if Path(binary) != user_bin_dir(t) / "rtk":
        t.logger.info(f"rtk is installed outside ~/.local/bin ({binary}); its package manager updates it.")
    elif not dry_run_all(t, "Would update the rtk CLI.") and not run_vendor_script(t, claude_tools.RTK_INSTALL_URL, "sh"):
        t.logger.error(f"Failed to update the rtk CLI. Run it manually: curl -fsSL {claude_tools.RTK_INSTALL_URL} | sh")


def _find_caveman(t: Tooling, path: str) -> str | None:
    found = shutil.which("caveman", path=path)
    if found:
        return found
    copies = (t.home / ".nvm/versions/node").glob("*/bin/caveman")
    newest = max(copies, key=lambda copy: claude_tools._node_version_key(copy.parent), default=None)
    return str(newest) if newest else None


def _update_caveman(t: Tooling) -> None:
    env = claude_tools._node_env(t)
    caveman = _find_caveman(t, env["PATH"])
    if not caveman:
        return
    home_dir = Path(caveman).parent
    npm = shutil.which("npm", path=str(home_dir))
    if not npm or Path(npm).parent != home_dir:
        t.logger.info(f"caveman at {caveman} has no npm beside it. Leaving it.")
        return
    env = {**env, "PATH": f"{home_dir}:{env['PATH']}"}
    _install_caveman(t, caveman, _caveman_prefix(caveman, home_dir.parent), env)


def _install_caveman(t: Tooling, caveman: str, prefix: list[str], env: dict[str, str]) -> None:
    if not prefix and not t.logger.dry_run and not _npm_holds_caveman(t, caveman, env):
        t.logger.warn(f"Could not confirm that npm would update the caveman at {caveman}. Skipping upgrade.")
        return
    if _update(t, "caveman CLI", [*CAVEMAN_UPDATE, *prefix], env):
        _update(t, "caveman proxy engine", [caveman, "setup", "--install"], env)


def _holds_caveman(modules: Path, caveman: str) -> bool:
    """True when `modules` holds the package that `caveman` runs. A version-manager shim does not link to a package, so any copy in `modules` counts."""
    package = modules / CAVEMAN_PACKAGE
    target = Path(caveman).resolve()
    return package.is_dir() and ("node_modules" not in target.parts or target.is_relative_to(package.resolve()))


def _caveman_prefix(caveman: str, prefix: Path) -> list[str]:
    """`--prefix` arguments that override a configured npm prefix; empty when `prefix` does not hold the package that `caveman` runs, as with version-manager shims."""
    return ["--prefix", str(prefix)] if _holds_caveman(prefix / "lib/node_modules", caveman) else []


def _npm_holds_caveman(t: Tooling, caveman: str, env: dict[str, str]) -> bool:
    """True when the folder `npm install -g` writes to holds the package that `caveman` runs."""
    result = t.run(["npm", "root", "-g"], env=env, capture_output=True, text=True)
    root = (result.stdout or "").strip()
    return result.returncode == 0 and bool(root) and _holds_caveman(Path(root), caveman)


PACKAGE_UPDATERS = (
    ("coderabbit", _update_coderabbit),
    ("ruff", _update_ruff),
    ("auditr", _update_auditr),
    ("cargo-audit", _update_cargo_audit),
    ("sdkman", _update_sdkman),
)


def _run_updater(t: Tooling, update: Callable[[Tooling], None]) -> None:
    try:
        update(t)
    except UPGRADE_ERRORS as error:
        t.logger.error(f"Could not update {update.__name__.removeprefix('_update_')}: {error}")


def upgrade_tools(t: Tooling, package_names: Collection[str]) -> None:
    """Rust, rtk and caveman are not tied to a preset package: every machine that has them gets the update.

    Rust goes first, because a new cargo-audit can need the new compiler.
    """
    wanted = [update for package, update in PACKAGE_UPDATERS if package in package_names]
    for update in (_update_rust, *wanted, _update_rtk, _update_caveman):
        _run_updater(t, update)
