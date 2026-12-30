"""Installs tools shipped as release artifacts; a failure at any stage warns and continues."""
from __future__ import annotations

import hashlib
import http.client
import os
import platform
import re
import shutil
import tarfile
import tempfile
import zipfile
import zlib
from collections.abc import Callable, Collection
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from dotfiles_setup.checksums import ChecksumError, DigestMismatchError, verify_file
from dotfiles_setup.deb_helpers import (
    _dpkg_listing,
    _dpkg_version,
    _install_deb_or_fix_broken,
    _is_older,
)
from dotfiles_setup.fsutil import install_executable, link_executable
from dotfiles_setup.release_specs import SpecData, load_specs
from dotfiles_setup.release_versions import probe_version, state_file_version
from dotfiles_setup.result import Err, Ok
from dotfiles_setup.rollback import RollbackLog
from dotfiles_setup.tooling import Tooling, dry_run_all

MSG_CONTINUING_SETUP = "Continuing with setup..."
SUPPORTED_ARCH = "x86_64"
SYSTEM_BIN_DIR = Path("/usr/local/bin")
SPECS_FILE = Path(__file__).resolve().parent.parent.parent / "packages" / "release_specs.json"
EXTRACT_ERRORS = (
    tarfile.TarError, zipfile.BadZipFile, zlib.error, EOFError, NotImplementedError, RuntimeError, OSError,
)
UPGRADE_ERRORS = (OSError, UnicodeError, http.client.HTTPException)
SONAR_PIN_FILE = "pinned-version"


@dataclass(frozen=True)
class Resolved:
    version: str
    url: str
    cache_key: str


@dataclass(frozen=True)
class ReleaseSpec:
    name: str
    is_installed: Callable[[Tooling], bool]
    resolve: Callable[[Tooling], Resolved]
    kind: Literal["targz", "zip", "deb", "binary"]
    install: Callable[[Tooling, Path, Path, Resolved], bool]
    binary: str | None = None
    begin_tracking: Callable[[Tooling, ReleaseSpec, RollbackLog | None], Callable[[], None]] | None = None


def user_bin_dir(t: Tooling) -> Path:
    return t.home / ".local" / "bin"


def tool_cache_dir(t: Tooling, tool: str) -> Path:
    root = Path(os.environ.get("XDG_CACHE_HOME") or t.home / ".cache")
    return root / "dotfiles-setup" / tool


def _store_in_cache(cache_dir: Path, cache_key: str, artifact: Path) -> None:
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        partial = cache_dir / f".{cache_key}.tmp"
        shutil.copy(artifact, partial)
        partial.replace(cache_dir / cache_key)
        for stale in cache_dir.iterdir():
            if stale.is_file() and stale.name != cache_key and not stale.name.startswith("."):
                stale.unlink()
    except OSError:
        pass


def _discard(t: Tooling, cached: Path) -> None:
    try:
        cached.unlink(missing_ok=True)
    except OSError as error:
        t.logger.warn(f"Could not remove {cached}: {error}")


def download_with_cache(
    t: Tooling, tool: str, resolved: Resolved, dest: Path, verify: Callable[[Path], None] = lambda _: None,
) -> bool:
    """`verify` runs on every artifact before it is returned or cached, and raises to refuse it."""
    cache_dir = tool_cache_dir(t, tool)
    cached = cache_dir / resolved.cache_key
    try:
        if cached.is_file() and cached.stat().st_size > 0:
            shutil.copy(cached, dest)
            verify(dest)
            return True
    except DigestMismatchError as error:
        t.logger.warn(f"Discarding the cached {tool} download: {error}")
        _discard(t, cached)
    except OSError:
        pass
    t.download(resolved.url, dest)
    verify(dest)
    _store_in_cache(cache_dir, resolved.cache_key, dest)
    return False


def skip(t: Tooling, error: str) -> bool:
    t.logger.error(error)
    t.logger.warn(MSG_CONTINUING_SETUP)
    return True


def _extract_zip(artifact: Path, temp_dir: Path) -> None:
    with zipfile.ZipFile(artifact) as archive:
        for info in archive.infolist():
            extracted = Path(archive.extract(info, temp_dir))
            mode = info.external_attr >> 16
            if mode and not info.is_dir():
                extracted.chmod(mode & 0o777)


def _extract_targz(artifact: Path, temp_dir: Path) -> None:
    with tarfile.open(artifact) as archive:
        archive.extractall(temp_dir, filter="data")


def _unpack(t: Tooling, spec: ReleaseSpec, artifact: Path, temp_dir: Path) -> bool:
    extractors = {"targz": (_extract_targz, "from tarball"), "zip": (_extract_zip, "installer")}
    if spec.kind not in extractors:
        return True
    extract, phrase = extractors[spec.kind]
    try:
        extract(artifact, temp_dir)
    except EXTRACT_ERRORS as error:
        skip(t, f"Failed to extract {spec.name} {phrase}: {type(error).__name__}: {error}")
        return False
    return True


def _track_binary(t: Tooling, spec: ReleaseSpec, changes: RollbackLog | None) -> Callable[[], None]:
    target = None if spec.binary is None else user_bin_dir(t) / spec.binary
    return _track_file(t, target, changes)


def _track_file(t: Tooling, target: Path | None, changes: RollbackLog | None) -> Callable[[], None]:
    def record() -> None:
        if changes is None or target is None:
            return
        changes.track(f"BIN_INSTALLED:{target}|{_sha256(target)}", dry_run=t.logger.dry_run)

    return record


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _fetch_and_install(
    t: Tooling, spec: ReleaseSpec, resolved: Resolved, temp_dir: Path, changes: RollbackLog | None = None,
) -> None:
    artifact = temp_dir / "artifact"
    suffix = f" v{resolved.version}" if resolved.version else ""
    t.logger.info(f"Fetching {spec.name}{suffix}...")
    try:
        cache_hit = download_with_cache(
            t, spec.name, resolved, artifact, lambda path: verify_file(t.checksums, resolved.url, path),
        )
    except ChecksumError as error:
        skip(t, f"Refusing {spec.name} download: {error}")
        return
    except (OSError, ValueError) as error:
        skip(t, f"Failed to download {spec.name} from {resolved.url}: {error}")
        return
    if cache_hit:
        t.logger.info("(using cached download)")
    if not _unpack(t, spec, artifact, temp_dir):
        return
    record = (spec.begin_tracking or _track_binary)(t, spec, changes)
    if not spec.install(t, temp_dir, artifact, resolved):
        skip(t, f"Failed to install {spec.name}.")
        return
    record()
    t.logger.success(f"{spec.name} installed successfully{suffix}.")


def _supported_arch(t: Tooling, spec: ReleaseSpec) -> bool:
    if platform.machine() == SUPPORTED_ARCH:
        return True
    t.logger.warn(f"Skipping {spec.name}: its release is built for {SUPPORTED_ARCH} only.")
    return False


def install_release(t: Tooling, spec: ReleaseSpec, changes: RollbackLog | None = None) -> None:
    t.logger.info(f"Installing {spec.name}...")
    if spec.is_installed(t):
        t.logger.info(f"{spec.name} is already installed. Skipping.")
        return
    _install_pin(t, spec, changes)


def _install_pin(t: Tooling, spec: ReleaseSpec, changes: RollbackLog | None = None) -> None:
    if not _supported_arch(t, spec):
        return
    resolved = spec.resolve(t)
    if dry_run_all(t, f"Would download and install {spec.name} v{resolved.version}"):
        return
    with tempfile.TemporaryDirectory() as temp_dir:
        _fetch_and_install(t, spec, resolved, Path(temp_dir), changes)


def aws_cli_root(t: Tooling) -> Path:
    return t.home / ".local" / "aws-cli"


def _awscli_install(t: Tooling, temp_dir: Path, _artifact: Path, _resolved: Resolved) -> bool:
    argv = [str(temp_dir / "aws" / "install"), "-i", str(aws_cli_root(t)), "-b", str(user_bin_dir(t)), "--update"]
    return t.run(argv).returncode == 0 and _ensure_aws_link(t)


def _version_key(executable: Path) -> tuple[tuple[int, ...], str]:
    name = executable.parent.parent.name
    return tuple(int(digits) for digits in re.findall(r"\d+", name)), name


def _aws_executable(root: Path) -> Path | None:
    versioned = sorted(root.glob("v2/*/bin/aws"), key=_version_key, reverse=True)
    return next((path for path in [root / "v2" / "current" / "bin" / "aws", *versioned] if is_executable(path)), None)


def _ensure_aws_link(t: Tooling) -> bool:
    """Ensures `~/.local/bin/aws` is an executable link into the tree, linking the newest executable when none is there. False, with an error, when the tree has no executable or a non-symlink file blocks the link."""
    link = user_bin_dir(t) / "aws"
    if is_executable(link):
        return True
    executable = _aws_executable(aws_cli_root(t))
    if executable is None:
        t.logger.error(f"The AWS CLI installer left no aws executable under {aws_cli_root(t)}; {link} was not linked.")
        return False
    match link_executable(executable, "aws", link.parent):
        case Err(error=message):
            t.logger.error(f"Cannot restore the aws command: {message}")
            return False
        case _:
            return True


def _tree_identity(root: Path, action: str) -> str:
    """The `|<dev>:<ino>` suffix that lets rollback tell the tree this install created from a directory put at the same path later; empty when it cannot be read. Empty for any action other than `TREE_INSTALLED`."""
    if action != "TREE_INSTALLED":
        return ""
    try:
        status = root.lstat()
    except OSError:
        return ""
    return f"|{status.st_dev}:{status.st_ino}"


def _awscli_tracking(t: Tooling, _spec: ReleaseSpec, changes: RollbackLog | None) -> Callable[[], None]:
    """Captured before the install. Tracks a new tree as `TREE_INSTALLED`, which always names the `aws` link; over an existing tree, tracks each link the install created as `LINK_INSTALLED`. The tree's device and inode are read after the install."""
    root, bin_dir = aws_cli_root(t), user_bin_dir(t)
    action = "LINK_INSTALLED" if root.exists() else "TREE_INSTALLED"
    existed = {name: (bin_dir / name).exists() for name in ("aws", "aws_completer")}

    def created(name: str) -> bool:
        return not existed[name] and (bin_dir / name).exists()

    def record() -> None:
        if changes is None:
            return
        if action == "TREE_INSTALLED" or created("aws"):
            changes.track(f"{action}:{root}|{bin_dir / 'aws'}{_tree_identity(root, action)}", dry_run=t.logger.dry_run)
        if created("aws_completer"):
            changes.track(f"LINK_INSTALLED:{root}|{bin_dir / 'aws_completer'}", dry_run=t.logger.dry_run)

    return record


def _jetbrains_binary(home: Path) -> Path:
    return home / ".local/share/JetBrains/Toolbox/bin/jetbrains-toolbox"


def _jetbrains_install(t: Tooling, temp_dir: Path, _artifact: Path, _resolved: Resolved) -> bool:
    binary = next((p for p in sorted(temp_dir.rglob("jetbrains-toolbox")) if p.is_file()), None)
    if binary is None:
        t.logger.error("Could not find jetbrains-toolbox binary in archive.")
        return False
    launcher = _jetbrains_binary(t.home)
    toolbox = launcher.parent.parent
    if toolbox.is_symlink():
        t.logger.error(f"Could not replace {launcher.parent}: {toolbox} is a symlink to another copy")
        return False
    return _try_replace_tree(t, binary.parent, launcher)


def _ijhttp_launcher(home: Path) -> Path:
    return home / ".local/share/ijhttp/ijhttp"


def _ijhttp_install(t: Tooling, temp_dir: Path, _artifact: Path, _resolved: Resolved) -> bool:
    launcher = next((p for p in sorted(temp_dir.rglob("ijhttp")) if p.is_file() and (p.parent / "lib").is_dir()), None)
    if launcher is None:
        t.logger.error("Could not find the ijhttp launcher and its lib directory in the archive.")
        return False
    return _try_replace_tree(t, launcher.parent, _ijhttp_launcher(t.home))


def _try_replace_tree(t: Tooling, source: Path, installed_launcher: Path) -> bool:
    try:
        _replace_tree(source, installed_launcher)
    except OSError as error:
        t.logger.error(f"Could not replace {installed_launcher.parent}: {error}")
        return False
    return True


def _replace_tree(source: Path, installed_launcher: Path) -> None:
    """Replaces the launcher's tree with a copy of `source` and restores the old tree when the swap fails.

    Raises OSError when the tree is a symlink or the copy or swap fails.
    """
    tree = installed_launcher.parent
    if tree.is_symlink():
        raise OSError(f"{tree} is a symlink to another copy")
    staging, old = (tree.with_name(f".{tree.name}.dfctl-{kind}") for kind in ("new", "old"))
    _restore_tree(tree, old)
    for leftover in (staging, old):
        shutil.rmtree(leftover, ignore_errors=True)
    try:
        shutil.copytree(source, staging)
        (staging / installed_launcher.name).chmod(0o755)
        _swap(staging, tree, old)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    shutil.rmtree(old, ignore_errors=True)


def _swap(staging: Path, tree: Path, old: Path) -> None:
    try:
        if tree.exists():
            tree.rename(old)
        staging.replace(tree)
    except BaseException:
        _restore_tree(tree, old)
        raise


def _restore_tree(tree: Path, old: Path) -> None:
    if old.exists() and not tree.exists():
        old.rename(tree)


def sonar_binary(home: Path) -> Path:
    return home / ".local/share/sonarqube-cli/bin/sonar"


def _sonar_installed(t: Tooling) -> bool:
    return shutil.which("sonar") is not None or is_executable(sonar_binary(t.home))


def _sonar_install(t: Tooling, _temp_dir: Path, artifact: Path, resolved: Resolved) -> bool:
    target = sonar_binary(t.home)
    linked = next((folder for folder in (target.parent, target.parent.parent) if folder.is_symlink()), None)
    if linked:
        t.logger.error(f"Could not write {target}: {linked} is a symlink to another copy")
        return False
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        install_executable(artifact, target)
    except OSError as error:
        t.logger.error(f"Could not write {target}: {error}")
        return False
    _write_sonar_pin(t, target, resolved.version.removeprefix("v"))
    return True


def _write_sonar_pin(t: Tooling, target: Path, version: str) -> None:
    pin = target.with_name(SONAR_PIN_FILE)
    try:
        pin.write_text(f"{version} {_sha256(target)}")
    except OSError as error:
        t.logger.warn(f"Could not write {pin}: {error}")


def _sonar_tracking(t: Tooling, _spec: ReleaseSpec, changes: RollbackLog | None) -> Callable[[], None]:
    target = sonar_binary(t.home)
    pin = target.with_name(SONAR_PIN_FILE)
    record_binary, record_pin = (_track_file(t, path, changes) for path in (target, pin))

    def record() -> None:
        record_binary()
        if pin.is_file():
            record_pin()

    return record


def _sonar_version(t: Tooling, managed: Path) -> str | None:
    """The pin file's version when it extends the version `sonar` prints and its digest matches the binary, else the printed version or None.

    `sonar` prints no build number, so only the pin file holds it.
    """
    printed = probe_version(t, "sonarqube-cli", managed)
    try:
        recorded, _, digest = managed.with_name(SONAR_PIN_FILE).read_text().strip().partition(" ")
        owned = digest == _sha256(managed)
    except (OSError, UnicodeError):
        return printed
    return recorded if owned and printed and recorded.startswith(f"{printed}.") else printed


def _uv_owned(t: Tooling, names: tuple[str, ...]) -> list[str]:
    return [name for name in names if name != "uvx" or not _is_foreign_link(t, user_bin_dir(t) / name)]


def _uv_install(t: Tooling, temp_dir: Path, artifact: Path, resolved: Resolved) -> bool:
    uvx = user_bin_dir(t) / "uvx"
    had_uvx = uvx.exists(follow_symlinks=False)
    # `uv` goes last: its version decides whether a later upgrade retries a half-done install.
    installed = all(_binary_install(name)(t, temp_dir, artifact, resolved) for name in _uv_owned(t, ("uvx", "uv")))
    if not installed and not had_uvx:
        _discard(t, uvx)
    return installed


def _uv_installed(t: Tooling) -> bool:
    return shutil.which("uv") is not None or is_executable(user_bin_dir(t) / "uv")


def _uv_tracking(t: Tooling, _spec: ReleaseSpec, changes: RollbackLog | None) -> Callable[[], None]:
    records = [_track_file(t, user_bin_dir(t) / name, changes) for name in _uv_owned(t, ("uv", "uvx"))]

    def record() -> None:
        for entry in records:
            entry()

    return record


def _deb_installed(package: str) -> Callable[[Tooling], bool]:
    return lambda t: re.search(rf"^ii {{2}}{re.escape(package)} ", _dpkg_listing(t), re.MULTILINE) is not None


def _user_bin_install(t: Tooling, source: Path, binary: str) -> bool:
    target = user_bin_dir(t) / binary
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        install_executable(source, target)
    except OSError as error:
        t.logger.error(f"Could not write {target}: {error}")
        return False
    return True


def _binary_install(binary: str) -> Callable[[Tooling, Path, Path, Resolved], bool]:
    def install(t: Tooling, temp_dir: Path, _artifact: Path, _resolved: Resolved) -> bool:
        found = sorted((p for p in temp_dir.rglob(binary) if p.is_file()), key=lambda p: (len(p.parts), str(p)))
        return bool(found) and _user_bin_install(t, found[0], binary)

    return install


def _raw_binary_install(binary: str) -> Callable[[Tooling, Path, Path, Resolved], bool]:
    return lambda t, _dir, artifact, _resolved: _user_bin_install(t, artifact, binary)


def is_executable(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def _user_bin_installed(binary: str) -> Callable[[Tooling], bool]:
    return lambda t: is_executable(user_bin_dir(t) / binary)


def _deb_install(package: str) -> Callable[[Tooling, Path, Path, Resolved], bool]:
    return lambda t, _dir, artifact, _resolved: _install_deb_or_fix_broken(t, artifact, package)


CUSTOM_BEHAVIOR: dict[str, tuple[Callable[[Tooling], bool], Callable[[Tooling, Path, Path, Resolved], bool]]] = {
    "zoom": (_deb_installed("zoom"), _deb_install("zoom")),
    "jetbrains-toolbox": (lambda t: is_executable(_jetbrains_binary(t.home)), _jetbrains_install),
    "ijhttp": (lambda t: is_executable(_ijhttp_launcher(t.home)), _ijhttp_install),
    "awscli": (_user_bin_installed("aws"), _awscli_install),
    "sonarqube-cli": (_sonar_installed, _sonar_install),
    "uv": (_uv_installed, _uv_install),
}
# None keeps a release with its own tree out of the `~/.local/bin` installs.
CUSTOM_BINARY_NAMES: dict[str, str | None] = {"awscli": "aws", "sonarqube-cli": None}
CUSTOM_TRACKING = {"awscli": _awscli_tracking, "uv": _uv_tracking, "sonarqube-cli": _sonar_tracking}


def _behavior(data: SpecData) -> tuple[Callable[[Tooling], bool], Callable[[Tooling, Path, Path, Resolved], bool]]:
    if data.package in CUSTOM_BEHAVIOR:
        return CUSTOM_BEHAVIOR[data.package]
    binary = data.binary or data.package
    place = _raw_binary_install if data.kind == "binary" else _binary_install
    return _user_bin_installed(binary), place(binary)


def _release_spec(data: SpecData) -> ReleaseSpec:
    resolved = Resolved(data.version, data.download_url, data.artifact_name)
    is_installed, install = _behavior(data)
    binary = CUSTOM_BINARY_NAMES.get(data.package, data.binary)
    return ReleaseSpec(
        data.name, is_installed, lambda _t: resolved, data.kind, install, binary, CUSTOM_TRACKING.get(data.package),
    )


def _load_spec_data() -> tuple[SpecData, ...]:
    match load_specs(SPECS_FILE):
        case Err(error=message):
            raise ValueError(message)
        case Ok(value=specs):
            unwired = [d.package for d in specs if not d.binary and d.package not in CUSTOM_BEHAVIOR]
            if unwired:
                raise ValueError(f"{SPECS_FILE} lists packages with no install behavior: {', '.join(unwired)}.")
            return specs


SPEC_DATA: dict[str, SpecData] = {d.package: d for d in _load_spec_data()}
RELEASE_SPECS: tuple[tuple[str, ReleaseSpec], ...] = tuple((p, _release_spec(d)) for p, d in SPEC_DATA.items())
PRIVILEGED_PACKAGES = frozenset({"zoom"})
USER_BINARY_SPECS = tuple((p, s) for p, s in RELEASE_SPECS if s.binary)
USER_SPECS = tuple((p, s) for p, s in RELEASE_SPECS if p not in PRIVILEGED_PACKAGES and not s.binary)
SYSTEM_SPECS = tuple((p, s) for p, s in RELEASE_SPECS if p in PRIVILEGED_PACKAGES)


def installers(
    specs: tuple[tuple[str, ReleaseSpec], ...], changes: RollbackLog | None = None,
) -> tuple[tuple[str, Callable[[Tooling], None]], ...]:
    return tuple((package, lambda t, spec=spec: install_release(t, spec, changes)) for package, spec in specs)


USER_RELEASE_INSTALLERS = installers(USER_SPECS)
SYSTEM_RELEASE_INSTALLERS = installers(SYSTEM_SPECS)
_SPECS = dict(RELEASE_SPECS)
LAZYDOCKER, ZOOM, JETBRAINS_TOOLBOX = (_SPECS[p] for p in ("lazydocker", "zoom", "jetbrains-toolbox"))
ISTIOCTL, AWSCLI, ZIZMOR = (_SPECS[p] for p in ("istioctl", "awscli", "zizmor"))
CHIP, IJHTTP = _SPECS["chip"], _SPECS["ijhttp"]
UPGRADABLE_DEBS: tuple[tuple[str, ReleaseSpec], ...] = (("zoom", ZOOM),)


def upgrade_release(t: Tooling, spec: ReleaseSpec, installed: str | None) -> None:
    if installed is None or not _supported_arch(t, spec):
        return
    resolved = spec.resolve(t)
    pinned = resolved.version.removeprefix("v")
    # A tool may print fewer parts than the pin, such as a version without its build number.
    older = _is_older(t, installed, ".".join(pinned.split(".")[:len(installed.split("."))]))
    if older is None:
        t.logger.warn(f"Could not compare {spec.name} v{installed} with the pinned v{pinned}. Skipping upgrade.")
        return
    if not older:
        t.logger.info(f"{spec.name} v{installed} is not older than the pinned v{pinned}. Skipping.")
        return
    if dry_run_all(t, f"Would upgrade {spec.name} from v{installed} to v{pinned}"):
        return
    with tempfile.TemporaryDirectory() as temp_dir:
        _fetch_and_install(t, spec, resolved, Path(temp_dir))


def ensure_user_bin_dir(t: Tooling, changes: RollbackLog | None) -> bool:
    """Creates `~/.local/bin` (mode 0755) and tracks it for rollback; False, with a warning, when it cannot be made."""
    target = user_bin_dir(t)
    if target.is_dir() or t.logger.dry_run:
        return True
    try:
        target.mkdir(parents=True)
        target.chmod(0o755)
    except OSError as error:
        t.logger.warn(f"Could not create {target}: {error}")
        return False
    if changes is not None:
        changes.track(f"DIR_CREATED:{target}", dry_run=False)
    return True


def _user_bin_dir_ready(t: Tooling, wanted: list[ReleaseSpec], changes: RollbackLog | None) -> bool:
    missing = platform.machine() == SUPPORTED_ARCH and any(not spec.is_installed(t) for spec in wanted)
    return ensure_user_bin_dir(t, changes) if missing else True


def install_user_binaries(
    t: Tooling, package_names: Collection[str], changes: RollbackLog | None = None,
) -> bool:
    """Installs each wanted pinned binary that is not an executable file in `~/.local/bin`, with no sudo. False when the directory cannot be created."""
    wanted = [spec for package, spec in USER_BINARY_SPECS if package in package_names]
    if not _user_bin_dir_ready(t, wanted, changes):
        return False
    for spec in wanted:
        install_release(t, spec, changes)
    return True


def _managed_path(t: Tooling, package: str, spec: ReleaseSpec) -> Path:
    """Where this repo puts the release; copies installed elsewhere are never upgraded."""
    if spec.binary:
        return user_bin_dir(t) / spec.binary
    trees = {"jetbrains-toolbox": _jetbrains_binary, "ijhttp": _ijhttp_launcher, "sonarqube-cli": sonar_binary}
    return trees[package](t.home)


def _installed_version(t: Tooling, package: str, managed: Path) -> str | None:
    if package == "jetbrains-toolbox":
        return state_file_version(managed.parent.parent / "state.json")
    if package == "sonarqube-cli":
        return _sonar_version(t, managed)
    return probe_version(t, package, managed)


def _is_foreign_link(t: Tooling, managed: Path) -> bool:
    """True for a symlink that resolves outside `~/.local/aws-cli`."""
    return managed.is_symlink() and not managed.resolve().is_relative_to((t.home / ".local/aws-cli").resolve())


def _report_other_copy(t: Tooling, spec: ReleaseSpec, managed: Path) -> None:
    other = shutil.which(managed.name)
    if other:
        t.logger.info(f"{spec.name} at {other} was not installed by dfctl. Leaving it.")


def _upgrade_managed(t: Tooling, package: str, spec: ReleaseSpec) -> None:
    managed = _managed_path(t, package, spec)
    if not managed.is_file():
        _report_other_copy(t, spec, managed)
        return
    if _is_foreign_link(t, managed):
        t.logger.info(f"{managed} is a link to another copy. Leaving it.")
        return
    if not is_executable(managed):
        _install_pin(t, spec)
        return
    installed = _installed_version(t, package, managed)
    if installed is None:
        t.logger.warn(f"Could not read the installed {spec.name} version. Skipping upgrade.")
    upgrade_release(t, spec, installed)


def upgrade_user_releases(t: Tooling, package_names: Collection[str]) -> None:
    """Installs the pin of each wanted no-sudo release whose installed version is older, never a downgrade. A managed file that is not executable cannot report a version, so it is replaced with the pin. A failed release is logged and the others still upgrade."""
    for package, spec in (*USER_BINARY_SPECS, *USER_SPECS):
        if package not in package_names:
            continue
        try:
            _upgrade_managed(t, package, spec)
        except UPGRADE_ERRORS as error:
            t.logger.error(f"Could not upgrade {spec.name}: {error}")


def _pending(t: Tooling, package_names: Collection[str], specs: tuple[tuple[str, ReleaseSpec], ...]) -> list[str]:
    if platform.machine() != SUPPORTED_ARCH:
        return []
    return [p for p, spec in specs if p in package_names and not spec.is_installed(t)]


def pending_system_releases(t: Tooling, package_names: Collection[str]) -> list[str]:
    """Names of wanted sudo-installed releases that are absent; empty on an unsupported architecture."""
    return _pending(t, package_names, SYSTEM_SPECS)


def pending_user_binaries(t: Tooling, package_names: Collection[str]) -> list[str]:
    """Names of wanted pinned binaries that are not executable files in `~/.local/bin`; empty on an unsupported architecture."""
    return _pending(t, package_names, USER_BINARY_SPECS)


def pending_user_releases(t: Tooling, package_names: Collection[str]) -> list[str]:
    """Names of wanted user-level release installs that are absent; empty on an unsupported architecture."""
    return _pending(t, package_names, USER_SPECS)


def upgrade_vendor_debs(t: Tooling, package_names: Collection[str]) -> None:
    """Installs the pinned version of each wanted vendor .deb whose installed version is older than the pin."""
    for package, spec in UPGRADABLE_DEBS:
        if package in package_names:
            upgrade_release(t, spec, _dpkg_version(t, package))
