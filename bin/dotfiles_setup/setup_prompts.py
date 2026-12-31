"""Terminal prompts for `dfctl setup`. End of input and Ctrl-C pass through to the caller."""
from __future__ import annotations

import getpass
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from dotfiles_setup.log import Logger

_YES_NO = {"y": True, "yes": True, "n": False, "no": False}


@dataclass(frozen=True)
class Prompts:
    ask: Callable[[str], str] = input
    hidden: Callable[[str], str] = getpass.getpass


@dataclass(frozen=True)
class Option:
    key: str
    description: str


def text(p: Prompts, label: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    return p.ask(f"{label}{suffix}: ").strip() or default


def yes_no(p: Prompts, label: str, *, default: bool) -> bool:
    suffix = "[Y/n]" if default else "[y/N]"
    while True:
        answer = p.ask(f"{label} {suffix} ").strip().lower()
        if not answer:
            return default
        if answer in _YES_NO:
            return _YES_NO[answer]


def choose(p: Prompts, logger: Logger, label: str, options: Sequence[Option], default: str) -> str:
    logger.say(f"{label}:")
    for number, option in enumerate(options, start=1):
        logger.say(f"  {number}) {option.key} - {option.description}")
    by_answer = {"": default} | {option.key: option.key for option in options}
    by_answer |= {str(number): option.key for number, option in enumerate(options, start=1)}
    while True:
        answer = text(p, f"{label}, number or name [{default}]")
        if answer in by_answer:
            return by_answer[answer]
        logger.say(f"Answer with a number from 1 to {len(options)}, or a name from the list.")
