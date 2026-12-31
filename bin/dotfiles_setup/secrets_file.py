"""Reads and replaces single `KEY=value` lines in secrets.env, never showing a value."""
from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

_SAFE_VALUE = re.compile(r"[A-Za-z0-9._-]+")


def is_valid(value: str) -> bool:
    """`.zshrc` runs the file as shell code, so only characters the shell takes literally are accepted."""
    return _SAFE_VALUE.fullmatch(value) is not None


def _assignment(name: str) -> re.Pattern[bytes]:
    return re.compile(rb"\s*(?:export\s+)?" + re.escape(name.encode()) + rb"\s*=(?P<value>.*)", re.DOTALL)


def has_secret(path: Path, name: str) -> bool:
    """Whether the last assignment, the one the shell keeps, has a value; a file that cannot be read has none.

    Anything but a regular file has none either, because reading a pipe can block."""
    try:
        if not path.is_file():
            return False
        lines = path.read_bytes().split(b"\n")
    except OSError:
        return False
    values = [found["value"].strip(b" \t\r'\"") for line in lines if (found := _assignment(name).match(line))]
    return bool(values and values[-1])


def _replaced(content: bytes, name: str, value: str) -> bytes:
    new = f"{name}={value}".encode()
    lines = content.removesuffix(b"\n").split(b"\n") if content else []
    matches = [index for index, line in enumerate(lines) if _assignment(name).match(line)]
    if not matches:
        return b"\n".join([*lines, new]) + b"\n"
    first, later = matches[0], set(matches[1:])
    kept = [new if index == first else line for index, line in enumerate(lines) if index not in later]
    return b"\n".join(kept) + b"\n"


def _write_atomically(path: Path, content: bytes) -> None:
    fd, temp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def set_secret(path: Path, name: str, value: str) -> None:
    """Leaves one line for `name` and keeps every other line and a symlink at `path`; the result is owner-only.

    Raises ValueError for a value that `is_valid` rejects, and OSError when the file is missing or cannot be written."""
    if not is_valid(value):
        raise ValueError(f"{name}: unsupported characters")
    target = path.resolve()
    _write_atomically(target, _replaced(target.read_bytes(), name, value))
