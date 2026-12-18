"""Remembers each transcript's parsed summary, so `cl-helper` reads only the transcripts that changed."""
from __future__ import annotations

import json
import os
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict
from pathlib import Path

from claude_session_find import Session, load_session
from dotfiles_setup.log import Logger

POOL_FROM = 8


def write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f"{path.name}.{os.getpid()}")
    try:
        with os.fdopen(os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as handle:
            handle.write(text)
        partial.replace(path)
    finally:
        partial.unlink(missing_ok=True)


def _read(cache: Path) -> dict:
    try:
        entries = json.loads(cache.read_text())
    except (OSError, ValueError):
        return {}
    return entries if isinstance(entries, dict) else {}


def _stamp(path: Path) -> list[int] | None:
    try:
        stat = path.stat()
    except OSError:
        return None
    return [stat.st_mtime_ns, stat.st_size]


def _cached(entry: object, stamp: list[int] | None) -> Session | None:
    try:
        saved, fields = entry
        if saved != stamp:
            return None
        return Session(**{**fields, "prs": tuple(fields["prs"]), "prompts": tuple(fields["prompts"])})
    except (TypeError, ValueError, KeyError):
        return None


def _load(path: Path) -> Session | None:
    try:
        return load_session(path)
    except OSError:
        return None


def _parse(paths: list[Path]) -> list[Session | None]:
    if len(paths) < POOL_FROM:
        return [_load(path) for path in paths]
    with ProcessPoolExecutor() as pool:
        return list(pool.map(_load, paths, chunksize=4))


def load_all(paths: list[Path], cache: Path) -> list[Session | None]:
    """Returns one session per path, in order, with None for a transcript that cannot be read."""
    known = _read(cache)
    stamps = {path: _stamp(path) for path in paths}
    found = {path: _cached(known.get(str(path)), stamps[path]) for path in paths}
    stale = [path for path in paths if found[path] is None and stamps[path]]
    found.update(zip(stale, _parse(stale)))
    if stale or len(known) != len(paths):
        try:
            _save(cache, stamps, found)
        except OSError as error:
            Logger(dry_run=False).error(f"cannot save the session cache: {error}")
    return [found[path] for path in paths]


def _save(cache: Path, stamps: dict, found: dict) -> None:
    entries = {str(path): [stamps[path], asdict(session)] for path, session in found.items() if session}
    write_private(cache, json.dumps(entries))
