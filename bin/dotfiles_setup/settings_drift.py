"""Detects hand edits to the generated ~/.claude/settings.json by comparing it
with the text the last install wrote."""
from __future__ import annotations

import difflib
import hashlib
import hmac
import json
import os
import re
from pathlib import Path
from typing import Any

from dotfiles_setup import fsutil

BASELINE_NAME = "settings.last-generated.json"
BASELINE_MODE = 0o600
SECRET_KEY = re.compile(r"token|secret|passw|api[_-]?key|_key$|^key$|auth|credential|cookie", re.IGNORECASE)
_SECRET_WORD = re.compile(r"token|secret|passw|key|auth|credential|cookie", re.IGNORECASE)
_AUTH_SCHEME = re.compile(r"\b(bearer|basic)\s+\S", re.IGNORECASE)
_ASSIGNED_NAME = re.compile(r"(?<![\w-])-*([A-Za-z_][\w-]*)\s*[:=]")
SECRETS_CHANGED = "secret values changed (redacted)\n"
_RUN_KEY = os.urandom(32)


def render(settings: dict[str, Any]) -> str:
    return json.dumps(settings, indent=2, ensure_ascii=False) + "\n"


def baseline_path(state_dir: Path) -> Path:
    return state_dir / BASELINE_NAME


def record_baseline(state_dir: Path, rendered: str) -> None:
    path = baseline_path(state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    fsutil.atomic_write_text(path, rendered, BASELINE_MODE)


def _fingerprint(value: Any) -> str:
    """Stands in for a secret: equal values give equal text within one run, so a changed secret still shows as
    drift; the key changes every run, so the printed hash cannot be checked against guessed secrets."""
    digest = hmac.new(_RUN_KEY, json.dumps(value, sort_keys=True).encode(), hashlib.sha256).hexdigest()
    return f"<redacted sha256:{digest[:16]}>"


def _redacted(value: Any) -> Any:
    if isinstance(value, dict):
        return {k: _fingerprint(v) if SECRET_KEY.search(k) else _redacted(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_redacted(item) for item in value]
    if isinstance(value, str) and _holds_credential(value):
        return _fingerprint(value)
    return value


def _holds_credential(text: str) -> bool:
    """True for a `Bearer` or `Basic` scheme, or a `NAME=value` / `name: value` pair whose name `SECRET_KEY` matches."""
    if _AUTH_SCHEME.search(text):
        return True
    return any(SECRET_KEY.search(match.group(1)) for match in _ASSIGNED_NAME.finditer(text))


def _redacted_text(text: str) -> str:
    """Returns the text unchanged when `_SECRET_WORD` does not match it, else one line with a fingerprint of the
    whole text, since a broken value cannot be isolated."""
    if not _SECRET_WORD.search(text):
        return text
    return f"<unparsable settings with secrets redacted, {_fingerprint(text)}>\n"


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    keys = [key for key, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ValueError("duplicate key")
    return dict(pairs)


def _parsed(text: str) -> Any:
    """The JSON value, or the raw text when it is not JSON or repeats a key, since a repeated key hides a value."""
    try:
        return json.loads(text, object_pairs_hook=_unique_keys)
    except ValueError:
        return text


def _canonical(data: Any) -> str:
    """Text form that keeps `true` and `1` apart, which Python equality does not."""
    return json.dumps(data, sort_keys=True, ensure_ascii=False)


def _shown(data: Any) -> str:
    if isinstance(data, str):
        return _redacted_text(data)
    return json.dumps(_redacted(data), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def drift_diff(target: Path, state_dir: Path) -> str:
    """Unified diff of the last generated settings against `target`, with secret values redacted.

    Returns an empty string when the real values match, or when there is nothing to compare (no baseline,
    target missing, or target a symlink). Returns `SECRETS_CHANGED` when the values differ but the redacted
    diff is empty."""
    baseline = baseline_path(state_dir)
    if target.is_symlink() or not target.is_file() or not baseline.is_file():
        return ""
    before = _parsed(baseline.read_text(encoding="utf-8", errors="replace"))
    after = _parsed(target.read_text(encoding="utf-8", errors="replace"))
    if _canonical(before) == _canonical(after):
        return ""
    diff = "".join(difflib.unified_diff(
        _shown(before).splitlines(keepends=True),
        _shown(after).splitlines(keepends=True),
        fromfile="last generated",
        tofile=str(target),
    ))
    return diff or SECRETS_CHANGED
