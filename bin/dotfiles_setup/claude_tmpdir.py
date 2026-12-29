"""Boot-time cleanup of Claude Code's temp directory, through systemd's user tmpfiles unit."""
from __future__ import annotations

import shutil
import subprocess
from typing import Any

from dotfiles_setup.log import Logger

UNIT = "systemd-tmpfiles-setup.service"
_ENABLE = ("systemctl", "--user", "enable", UNIT)


def enable_boot_cleanup(logger: Logger, claude_settings: dict[str, Any], run=subprocess.run) -> None:
    """Enables the unit that applies `user-tmpfiles.d/claude-tmp.conf`, without starting it.

    No-op unless the settings move the temp directory and `systemctl` is on PATH. Warns instead of raising.
    """
    if "CLAUDE_CODE_TMPDIR" not in claude_settings.get("env", {}) or shutil.which("systemctl") is None:
        return
    if logger.dry_run_notice(f"Would enable the user unit {UNIT}."):
        return
    try:
        result = run(_ENABLE, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    except OSError as exc:
        logger.warn(f"Could not enable {UNIT}: {exc}")
        return
    if result.returncode != 0:
        logger.warn(f"`{' '.join(_ENABLE)}` failed: {result.stderr.strip()}")
