"""Drops a retired overlay from the saved state, so apply stops holding back removals for it (see overlay.py)."""
from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from dotfiles_setup.result import Err, Ok, Result
from dotfiles_setup.state import MachineState


def forget(saved: MachineState, detected: Path | None, now: str) -> Result[MachineState]:
    """The saved state without its overlay; an Err while apply would still detect one, which would only save it again."""
    if detected is None:
        return Ok(replace(saved, overlay_root=None, updated_at=now))
    if saved.overlay_root is not None and detected == Path(saved.overlay_root):
        return Err(
            f"An overlay is still detected at {detected}. Unstow its packages "
            f"(stow -d {detected} -t ~ -D <package>), move or delete it, then run 'dfctl overlay forget' again."
        )
    return Err(
        f"Apply already uses the overlay at {detected} and replaces the saved {saved.overlay_root} on its next "
        "run; there is nothing to forget."
    )
