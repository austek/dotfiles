"""Reads the version of an installed release artifact."""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

from dotfiles_setup.tooling import Tooling

VERSION_PROBE_TIMEOUT_SECONDS = 10
DOTTED_VERSION = r"(\d+(?:\.\d+)+)"
VERSION_ARGS: dict[str, tuple[str, ...]] = {
    "actionlint": ("-version",),
    "auditr": ("version",),
    "gitleaks": ("version",),
    "helm": ("version", "--short"),
    "istioctl": ("version", "--remote=false"),
    "kind": ("version",),
    "kubeconform": ("-v",),
    "kubectl": ("version", "--client"),
    "sops": ("--version", "--disable-version-check"),
}
VERSION_PATTERNS = {"ijhttp": rf"Build: {DOTTED_VERSION}"}


def probe_version(t: Tooling, package: str, executable: Path) -> str | None:
    """The first dotted version number in stdout, or the package's `VERSION_PATTERNS` match, without a leading `v`.

    None when the probe times out, cannot start, prints undecodable output, exits non-zero or finds no match.
    """
    argv = [str(executable), *VERSION_ARGS.get(package, ("--version",))]
    try:
        result = t.run(argv, capture_output=True, text=True, timeout=VERSION_PROBE_TIMEOUT_SECONDS)
    except (subprocess.TimeoutExpired, OSError, UnicodeError) as error:
        t.logger.warn(f"Could not run {' '.join(argv)}: {error}")
        return None
    if result.returncode != 0:
        t.logger.warn(f"{' '.join(argv)} exited with status {result.returncode}.")
        return None
    match = re.search(VERSION_PATTERNS.get(package, DOTTED_VERSION), result.stdout or "")
    return match.group(1) if match else None


def state_file_version(state_file: Path) -> str | None:
    """`appVersion` from a JetBrains Toolbox `state.json`, or None when it cannot be read or is not a string.

    Toolbox has no version flag and updates itself, so this is what it last ran as.
    """
    try:
        version = json.loads(state_file.read_text()).get("appVersion")
    except (OSError, ValueError, AttributeError):
        return None
    return version if isinstance(version, str) else None
