"""The answers last confirmed in `dfctl setup`. Only the wizard reads them, as defaults for its next run."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from pathlib import Path

from dotfiles_setup.fsutil import atomic_write_text


@dataclass(frozen=True)
class SavedAnswers:
    """`key` is the name of the public key file, or `skip`.

    `state_stamp` is the `updated_at` of the machine state when the answers were saved."""

    preset: str | None = None
    key: str | None = None
    remote_control: bool | None = None
    state_stamp: str | None = None


def _file(state_dir: Path) -> Path:
    return state_dir / "setup.json"


def _is_valid(answers: SavedAnswers) -> bool:
    names = (answers.preset, answers.key, answers.state_stamp)
    return all(isinstance(name, str | None) for name in names) and isinstance(answers.remote_control, bool | None)


def load_answers(state_dir: Path, state_stamp: str | None) -> SavedAnswers:
    """A missing or damaged file reads as no answers. After an `apply` that saved a new state, only the key counts."""
    try:
        answers = SavedAnswers(**json.loads(_file(state_dir).read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return SavedAnswers()
    if not _is_valid(answers):
        return SavedAnswers()
    return answers if answers.state_stamp == state_stamp else SavedAnswers(key=answers.key)


def save_answers(state_dir: Path, answers: SavedAnswers) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_text(_file(state_dir), json.dumps(asdict(answers)) + "\n", 0o600)
