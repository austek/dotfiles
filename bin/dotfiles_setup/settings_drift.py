"""Detects hand edits to the generated ~/.claude/settings.json by comparing it
with the text the last install wrote."""
from __future__ import annotations

import difflib
import hashlib
import json
import re
from pathlib import Path
from typing import Any

from dotfiles_setup import fsutil

BASELINE_NAME = "settings.last-generated.json"
BASELINE_MODE = 0o600
SECRET_KEY = re.compile(r"token|secret|passw|api_?key|_key$|^key$|auth|credential|cookie", re.IGNORECASE)
_QUOTED_PAIR = re.compile(r'("((?:[^"\\]|\\.)*)"\s*:\s*)("(?:[^"\\]|\\.)*")')


def render(settings: dict[str, Any]) -> str:
    return json.dumps(settings, indent=2, ensure_ascii=False) + "\n"


def baseline_path(state_dir: Path) -> Path:
    return state_dir / BASELINE_NAME


def record_baseline(state_dir: Path, rendered: str) -> None:
    path = baseline_path(state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    fsutil.atomic_write_text(path, rendered, BASELINE_MODE)


def _fingerprint(value: Any) -> str:
    """Stands in for a secret: equal values give equal text, so a changed secret still shows as drift."""
    digest = hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
    return f"<redacted sha256:{digest[:8]}>"


def _redacted(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _fingerprint(v) if SECRET_KEY.search(k) else _redacted(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redacted(item) for item in value]
    return value


def _redacted_text(text: str) -> str:
    def replace(match: re.Match[str]) -> str:
        if not SECRET_KEY.search(match.group(2)):
            return match.group(0)
        return match.group(1) + json.dumps(_fingerprint(match.group(3)))
    return _QUOTED_PAIR.sub(replace, text)


def _normalized(text: str) -> str:
    """Canonical JSON with secret values replaced by fingerprints; text that is not JSON gets the same replacement by pattern."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return _redacted_text(text)
    return json.dumps(_redacted(data), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def drift_diff(target: Path, state_dir: Path) -> str:
    """Unified diff of the last generated settings against `target`; empty
    when they match, or when there is nothing to compare (no baseline yet,
    target missing, or target a symlink)."""
    baseline = baseline_path(state_dir)
    if target.is_symlink() or not target.is_file() or not baseline.is_file():
        return ""
    before = _normalized(baseline.read_text(encoding="utf-8", errors="replace"))
    after = _normalized(target.read_text(encoding="utf-8", errors="replace"))
    return "".join(difflib.unified_diff(
        before.splitlines(keepends=True),
        after.splitlines(keepends=True),
        fromfile="last generated",
        tofile=str(target),
    ))