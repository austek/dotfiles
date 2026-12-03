"""Prints apt's sources as JSON: the enabled official Ubuntu binary suites, and every file python3-apt loads.

Runs under the system python, which carries python3-apt; it must not import dotfiles_setup.
"""
from __future__ import annotations

import json
from collections.abc import Iterable
from typing import Any


def describe(official: Iterable[Any], loaded: Iterable[Any]) -> str:
    """`official` lists `file`, `uri`, `suite` and `components` of each enabled `deb` entry; `files` lists every file in `loaded`."""
    return json.dumps({
        "official": [
            {"file": entry.file, "uri": entry.uri, "suite": entry.dist, "components": list(entry.comps)}
            for entry in official
            if entry.type == "deb" and not entry.disabled
        ],
        "files": sorted({entry.file for entry in loaded}),
    })


def main() -> None:
    from aptsources.distro import get_distro
    from aptsources.sourceslist import SourcesList

    sources = SourcesList(deb822=True)
    distro = get_distro()
    distro.get_sources(sources)
    print(describe(distro.main_sources + distro.child_sources, sources.list))


if __name__ == "__main__":
    main()
