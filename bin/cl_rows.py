"""Picker rows for `cl`: running Claude Code sessions and stopped ones."""
from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime
from pathlib import PurePath

from claude_session_find import Session

ASKS, FINISHED, NEEDS_YOU, READY, BUSY, STOPPED = range(6)
_STATES = {"waiting": (ASKS, "ASKS"), "idle": (FINISHED, "FINISHED")}


@dataclass(frozen=True)
class Row:
    rank: int
    label: str
    action: str
    name: str
    cwd: str
    target: str
    session: str = ""

    def line(self) -> str:
        fields = (self.label, self.action, self.name, self.cwd, self.target)
        return "\t".join(re.sub(r"[\t\r\n]", " ", value) for value in fields)


@dataclass(frozen=True)
class Pane:
    socket: str
    target: str
    pid: int


def slug(name: str) -> str:
    return re.sub(r"[^a-z0-9_]+", "-", name.lower()).strip("-")


def label(state: str, title: str, cwd: str, note: str = "") -> str:
    return f"{state:<9} {title[:40]:<40} {PurePath(cwd).name[:24]:<24} {note}".rstrip()


def _pane_of(pid: int, panes: dict[int, Pane], parent_of: Callable[[int], int | None]) -> Pane | None:
    while pid and pid > 1:
        if pid in panes:
            return panes[pid]
        pid = parent_of(pid) or 0
    return None


def _unique(name: str, taken: set[str]) -> str:
    candidate, number = name, 1
    while candidate in taken:
        number += 1
        candidate = f"{name}-{number}"
    taken.add(candidate)
    return candidate


def _running_row(agent: dict, name: str, pane: Pane | None) -> Row:
    rank, state = _STATES.get(agent.get("status"), (BUSY, "busy"))
    cwd, title = str(agent.get("cwd", "")), str(agent.get("name") or name)
    note = "" if pane else "(no tmux)"
    action, target = ("attach", f"{pane.socket}|{pane.target}") if pane else ("none", str(agent.get("sessionId", "")))
    return Row(rank, label(state, title, cwd, note), action, name, cwd, target, str(agent.get("sessionId", "")))


def running_rows(agents: list[dict], panes: list[Pane], parent_of: Callable[[int], int | None]) -> list[Row]:
    by_pid = {pane.pid: pane for pane in panes}
    taken: set[str] = set()
    rows = []
    for agent in sorted(agents, key=lambda a: a.get("startedAt", 0)):
        name = _unique(slug(str(agent.get("name") or "")) or "session", taken)
        rows.append(_running_row(agent, name, _pane_of(agent.get("pid", 0), by_pid, parent_of)))
    return rows[::-1]


def _stopped_row(session: Session) -> Row:
    when = datetime.fromtimestamp(session.modified).strftime("%Y-%m-%d %H:%M")
    text = label("old", " ".join(session.title.split()) or "(untitled)", session.cwd, when)
    return Row(STOPPED, text, "resume", slug(session.title)[:60], session.cwd, session.id)


def stopped_rows(sessions: Iterable[Session], running_ids: set[str], limit: int | None = 20) -> list[Row]:
    stopped = sorted((s for s in sessions if s.id not in running_ids), key=lambda s: s.modified, reverse=True)
    return [_stopped_row(s) for s in stopped[:limit]]
