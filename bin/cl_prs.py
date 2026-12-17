"""Your open pull requests as `cl` picker rows, read through `gh` and cached."""
from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Iterable
from pathlib import Path

from cl_rows import NEEDS_YOU, READY, Row, label, slug
from claude_session_find import Session

QUERY = """
query {
  viewer { login }
  search(query: "is:pr is:open author:@me", type: ISSUE, first: 50) {
    nodes { ... on PullRequest {
      url number title isDraft mergeable mergeStateStatus reviewDecision
      repository { nameWithOwner }
      commits(last: 1) { nodes { commit { statusCheckRollup { state } } } }
      reviewThreads(first: 50) { nodes { isResolved comments(last: 1) { nodes { author { login } } } } }
    } }
  }
}
"""
_STATES = {"needs_you": (NEEDS_YOU, "PR"), "ready": (READY, "MERGE")}


def _rollup(node: dict) -> str:
    commits = node.get("commits", {}).get("nodes") or [{}]
    return (commits[-1].get("commit", {}).get("statusCheckRollup") or {}).get("state", "")


def _awaits_reply(thread: dict, viewer: str) -> bool:
    comments = thread.get("comments", {}).get("nodes") or [{}]
    return not thread.get("isResolved") and (comments[-1].get("author") or {}).get("login") != viewer


def pr_state(node: dict, viewer: str) -> str | None:
    threads = node.get("reviewThreads", {}).get("nodes") or []
    failed = _rollup(node) in ("FAILURE", "ERROR") or node.get("reviewDecision") == "CHANGES_REQUESTED"
    if failed or any(_awaits_reply(thread, viewer) for thread in threads):
        return "needs_you"
    clean = node.get("mergeable") == "MERGEABLE" and node.get("mergeStateStatus") == "CLEAN"
    return "ready" if clean and not node.get("isDraft") else None


def _destination(url: str, repo: str, sessions: list[Session], running: dict[str, Row],
                 find_clone: Callable[[str], str | None]) -> tuple[str, str, str, str]:
    linked = next((s for s in sessions if url in s.prs), None)
    if linked and (row := running.get(linked.id)):
        return row.action, row.name, row.cwd, row.target
    if linked:
        return "resume", slug(linked.title)[:60], linked.cwd, linked.id
    clone = find_clone(repo)
    return ("land" if clone else "none"), slug(repo), clone or "", url


def _pr_row(node: dict, state: str, *context) -> Row:
    rank, word = _STATES[state]
    repo = node["repository"]["nameWithOwner"]
    title = f"#{node['number']} {node['title']}"
    return Row(rank, label(word, title, repo), *_destination(node["url"], repo, *context))


def _answer(payload: dict) -> tuple[str, list]:
    try:
        data = payload["data"]
        return data["viewer"]["login"], list(data["search"]["nodes"])
    except (KeyError, TypeError):
        return "", []


def _row_of(node: object, viewer: str, *context) -> Row | None:
    """Returns no row for a pull request that needs nothing, or that is missing fields."""
    try:
        state = pr_state(node, viewer)
        return _pr_row(node, state, *context) if state else None
    except (AttributeError, KeyError, TypeError):
        return None


def pr_rows(payload: dict, sessions: Iterable[Session], running: list[Row],
            find_clone: Callable[[str], str | None]) -> list[Row]:
    viewer, nodes = _answer(payload)
    newest = sorted(sessions, key=lambda s: s.modified, reverse=True)
    context = (newest, {row.session: row for row in running if row.session}, find_clone)
    return [row for node in nodes if (row := _row_of(node, viewer, *context))]


def fetch(run=subprocess.run) -> dict | None:
    command = ["gh", "api", "graphql", "-f", f"query={QUERY}"]
    try:
        result = run(command, capture_output=True, text=True, timeout=20, check=False)
        payload = json.loads(result.stdout) if result.returncode == 0 else {}
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        return None
    return payload if payload.get("data") else None


def read_cache(path: Path, now: float, ttl: float = 300, max_age: float = 86400) -> tuple[dict, bool]:
    """Returns the cached answer and whether to refresh it. An answer older than `max_age` is dropped."""
    try:
        payload, age = json.loads(path.read_text()), now - path.stat().st_mtime
    except (OSError, ValueError):
        return {}, True
    if age > max_age or not isinstance(payload, dict):
        return {}, True
    return payload, age > ttl


def _remote_urls(repo: Path) -> str:
    command = ["git", "-C", str(repo), "config", "--get-regexp", r"^remote\.(origin|upstream)\.url$"]
    return subprocess.run(command, capture_output=True, text=True, check=False, timeout=10).stdout


def clone_of(name_with_owner: str, root: Path) -> str | None:
    wanted = name_with_owner.lower()
    for repo in sorted(root.glob(f"*/{name_with_owner.split('/')[-1]}")):
        for line in _remote_urls(repo).splitlines():
            url = line.split()[-1].lower().removesuffix(".git")
            if url.endswith((f"/{wanted}", f":{wanted}")):
                return str(repo)
    return None
