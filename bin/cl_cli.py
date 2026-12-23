"""`cl-helper`: prints the `cl` picker rows and refreshes the pull request cache."""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

from cl_cache import load_all, write_private
from cl_prs import clone_of, fetch, pr_rows, read_cache
from cl_rows import WARNING, Pane, Row, running_rows, stopped_rows
from claude_session_find import DEFAULT_ROOT, Session, load_sessions, matches
from dotfiles_setup.log import Logger

PANE_FORMAT = "#{pane_pid} #{session_name}:#{window_id}.#{pane_id}"


def _output(command: list[str]) -> str:
    env = {name: value for name, value in os.environ.items() if name != "TMUX"}
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=10, check=False, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout if result.returncode == 0 else ""


def _agents() -> list[dict] | None:
    """Returns the running sessions, or None when Claude Code gave no list."""
    try:
        agents = json.loads(_output(["claude", "agents", "--json"]))
    except json.JSONDecodeError:
        agents = None
    if isinstance(agents, list):
        return [agent for agent in agents if isinstance(agent, dict)]
    Logger(dry_run=False).error("`claude agents --json` gave no list; cannot tell which sessions are running")
    return None


def _sockets() -> list[str]:
    folder = Path(os.environ.get("XDG_RUNTIME_DIR") or "/nonexistent") / "claude-foothold"
    return ["", *(str(path) for path in sorted(folder.glob("*")) if path.is_socket())]


def _panes() -> list[Pane]:
    panes = []
    for socket in _sockets():
        server = ["-S", socket] if socket else []
        for line in _output(["tmux", *server, "list-panes", "-a", "-F", PANE_FORMAT]).splitlines():
            pid, _, target = line.partition(" ")
            if pid.isdigit():
                panes.append(Pane(socket, target, int(pid)))
    return panes


def _parent_of(pid: int) -> int | None:
    try:
        return int(Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[1])
    except (OSError, IndexError, ValueError):
        return None


def _cache_path() -> Path:
    base = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(base) / "dotfiles" / "cl" / "prs.json"


def _refresh_in_background() -> None:
    command = [sys.executable, str(Path(__file__).with_name("cl-helper")), "refresh-prs"]
    quiet = subprocess.DEVNULL
    try:
        subprocess.Popen(command, stdin=quiet, stdout=quiet, stderr=quiet, start_new_session=True)
    except OSError:
        return  # The refresh is optional: session rows must still print.


def _cached_prs() -> dict:
    """Returns the cached pull request answer and starts a refresh when it is stale."""
    payload, stale = read_cache(_cache_path(), time.time())
    if stale:
        _refresh_in_background()
    return payload


def _pr_rows(payload: dict, sessions: list[Session], running: list[Row]) -> list[Row]:
    root = Path(os.environ.get("WORKSPACE_ROOT") or Path.home() / "Workspace")
    return pr_rows(payload, sessions, running, lambda repo: clone_of(repo, root))


def _has_words(row: Row, words: Sequence[str]) -> bool:
    line = row.line().lower()
    return all(word.lower() in line for word in words)


def _sessions() -> list[Session]:
    cache = _cache_path().with_name("sessions.json")
    return list(load_sessions(DEFAULT_ROOT, lambda paths: load_all(paths, cache)))


def _unsure(row: Row) -> Row:
    """Makes a resume ask first, for when the row's session may already be running."""
    if row.action != "resume":
        return row
    return replace(row, action="ask", label=f"{row.label} (may be running)")


def _no_list_warning() -> Row:
    """Stays visible while fzf owns the screen, which hides the message on stderr."""
    text = "WARN      claude agents gave no list; running sessions are not shown"
    return Row(WARNING, text, "warn", "", "", "")


def _rows(args: argparse.Namespace) -> list[Row]:
    active = not (args.running or args.stopped)
    old = args.stopped or args.with_stopped
    agents = _agents()
    running = running_rows(agents or [], _panes(), _parent_of)
    sessions = _sessions() if old or active else []
    live = running if args.running or active else []
    payload = _cached_prs()
    prs = _pr_rows(payload, sessions, running) if active else []
    rows = [row for row in (*live, *prs) if _has_words(row, args.words)]
    if old:
        found = [s for s in sessions if matches(s, args.words)]
        rows += stopped_rows(found, {row.session for row in running}, None if args.all else 20)
    if agents is None:
        rows = [_no_list_warning(), *map(_unsure, rows)]
    return sorted(rows, key=lambda row: row.rank)


def _with_header(rows: list[Row], hint: str) -> list[Row]:
    """Puts one unpickable row first, holding any warning and the hint."""
    warnings = [row.label for row in rows if row.rank == WARNING]
    header = Row(WARNING, "  ".join([*warnings, hint]), "warn", "", "", "")
    return [header, *rows[len(warnings):]]


def _print_rows(args: argparse.Namespace) -> int:
    rows = _rows(args)
    if args.header is not None:
        rows = _with_header(rows, args.header)
    sys.stdout.write("".join(f"{row.line()}\n" for row in rows))
    return 0


def _refresh_prs(_: argparse.Namespace) -> int:
    payload = fetch()
    if payload is None:
        return 1
    write_private(_cache_path(), json.dumps(payload))
    return 0


def _is_running(args: argparse.Namespace) -> int:
    agents = _agents()
    if agents is None:
        return 2
    return 0 if any(agent.get("sessionId") == args.session for agent in agents) else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="cl-helper", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    rows = commands.add_parser("rows", help="print picker rows")
    for flag in ("--running", "--stopped", "--with-stopped", "--all"):
        rows.add_argument(flag, action="store_true")
    rows.add_argument("--header", help="print this text first, as a row that cannot be picked")
    rows.add_argument("words", nargs="*")
    rows.set_defaults(handler=_print_rows)
    running = commands.add_parser("running", help="exit 0 if the session is running, 1 if not, 2 if unknown")
    running.add_argument("session")
    running.set_defaults(handler=_is_running)
    commands.add_parser("refresh-prs",help="rewrite the pull request cache").set_defaults(handler=_refresh_prs)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.handler(args)
