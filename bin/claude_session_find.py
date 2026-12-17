"""Find Claude Code sessions by keyword and print the command that resumes each.

    claude-session-find [-n LIMIT] [--root DIR] [KEYWORD ...]

A session matches when every keyword appears, case-insensitively, in its title, directory, branch, linked PR URLs
or the prompts typed into it. Sessions with no recorded directory are skipped. No keywords lists the most recent sessions.
"""
from __future__ import annotations

import argparse
import json
import re
import shlex
import sys
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

DEFAULT_ROOT = Path.home() / ".claude" / "projects"
DEFAULT_LIMIT = 20
TITLE_KEYS = {"custom-title": "customTitle", "ai-title": "aiTitle"}


@dataclass(frozen=True)
class Session:
    id: str
    title: str
    cwd: str
    branch: str
    prs: tuple[str, ...]
    prompts: tuple[str, ...]
    modified: float

    def haystack(self) -> str:
        return "\n".join((self.title, self.cwd, self.branch, *self.prs, *self.prompts)).lower()

    def resume_command(self, config_dir: Path | None = None) -> str:
        env = f"CLAUDE_CONFIG_DIR={shlex.quote(str(config_dir))} " if config_dir else ""
        return f"cd {shlex.quote(self.cwd)} && {env}claude --resume {self.id}"


@dataclass
class _Draft:
    titles: dict[str, str] = field(default_factory=dict)
    cwd: str = ""
    branch: str = ""
    prs: list[str] = field(default_factory=list)
    prompts: list[str] = field(default_factory=list)


def read_records(path: Path) -> Iterator[dict]:
    with path.open(encoding="utf-8", errors="replace") as handle:
        for line in handle:
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(record, dict):
                yield record


def prompt_text(record: dict) -> str:
    message = record.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if isinstance(content, str):
        return content.strip()
    if not isinstance(content, list):
        return ""
    texts = (b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text")
    return "\n".join(texts).strip()


def absorb(draft: _Draft, record: dict) -> None:
    if record.get("isMeta") or record.get("isSidechain"):
        return
    kind = record.get("type")
    draft.cwd = draft.cwd or str(record.get("cwd") or "")
    draft.branch = draft.branch or str(record.get("gitBranch") or "")
    if kind in TITLE_KEYS:
        draft.titles[kind] = str(record.get(TITLE_KEYS[kind]) or "")
    elif kind == "pr-link" and record.get("prUrl"):
        draft.prs.append(str(record["prUrl"]))
    elif record.get("type") == "user" and (text := prompt_text(record)):
        draft.prompts.append(text)


def load_session(path: Path) -> Session:
    draft = _Draft()
    for record in read_records(path):
        absorb(draft, record)
    title = draft.titles.get("custom-title") or draft.titles.get("ai-title") or (draft.prompts[:1] or [""])[0][:80]
    return Session(path.stem, title, draft.cwd, draft.branch, tuple(draft.prs), tuple(draft.prompts), path.stat().st_mtime)


def project_dir_name(cwd: str) -> str:
    return re.sub(r"[^A-Za-z0-9]", "-", cwd)


def _readable_sessions(root: Path) -> Iterator[tuple[tuple[bool, float], Session]]:
    for path in root.glob("*/*.jsonl"):
        try:
            session = load_session(path)
        except OSError:
            continue
        if session.cwd:
            yield (path.parent.name == project_dir_name(session.cwd), session.modified), session


def load_sessions(root: Path) -> Iterator[Session]:
    best = {session.id: session for _, session in sorted(_readable_sessions(root), key=lambda ranked: ranked[0])}
    yield from best.values()


def matches(session: Session, keywords: Sequence[str]) -> bool:
    haystack = session.haystack()
    return all(keyword.lower() in haystack for keyword in keywords)


def search(root: Path, keywords: Sequence[str], limit: int) -> list[Session]:
    found = (s for s in load_sessions(root) if matches(s, keywords))
    return sorted(found, key=lambda s: s.modified, reverse=True)[:limit]


def format_session(session: Session, root: Path = DEFAULT_ROOT) -> str:
    when = datetime.fromtimestamp(session.modified).strftime("%Y-%m-%d %H:%M")
    head = f"{when}  {session.title or '(untitled)'}  [{session.branch or '-'}]"
    config_dir = None if root == DEFAULT_ROOT else root.parent
    return f"{head}\n    {session.resume_command(config_dir)}"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="claude-session-find", description=__doc__.splitlines()[0])
    parser.add_argument("keywords", nargs="*", help="every keyword must match")
    parser.add_argument("-n", "--limit", type=int, default=DEFAULT_LIMIT, help="most recent sessions to show")
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT, help="Claude projects directory")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.root.is_dir():
        print(f"claude-session-find: no such directory: {args.root}", file=sys.stderr)
        return 2
    sessions = search(args.root, args.keywords, args.limit)
    print("\n".join(format_session(s, args.root) for s in sessions))
    return 0 if sessions else 1
