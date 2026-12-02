"""Python bytecode caches appear in a stow package when a script there runs; they are never linked."""
from __future__ import annotations

from pathlib import Path

CACHE_DIR = "__pycache__"
STOW_IGNORE = f"--ignore={CACHE_DIR}"


def in_cache(path: Path, package_dir: Path) -> bool:
    return CACHE_DIR in path.relative_to(package_dir).parts
