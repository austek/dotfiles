import json
import os
import subprocess

import pytest
from cl_prs import clone_of, fetch, pr_rows, pr_state, read_cache
from cl_rows import Row
from claude_session_find import Session


def _node(rollup="SUCCESS", decision=None, threads=(), merge="CLEAN", draft=False):
    return {
        "url": "u", "number": 7, "title": "t", "isDraft": draft, "mergeable": "MERGEABLE",
        "mergeStateStatus": merge, "reviewDecision": decision, "repository": {"nameWithOwner": "o/r"},
        "commits": {"nodes": [{"commit": {"statusCheckRollup": {"state": rollup}}}]},
        "reviewThreads": {"nodes": [{"isResolved": r, "comments": {"nodes": [{"author": {"login": a}}]}}
                                    for r, a in threads]},
    }


@pytest.mark.parametrize("node,state", [
    (_node(rollup="FAILURE"), "needs_you"), (_node(decision="CHANGES_REQUESTED"), "needs_you"),
    (_node(threads=[(False, "bot")]), "needs_you"), (_node(threads=[(False, "me")]), "ready"),
    (_node(threads=[(True, "bot")]), "ready"), (_node(merge="BLOCKED"), None), (_node(draft=True), None),
])
def test_pr_state(node, state):
    assert pr_state(node, "me") == state


def _payload(node):
    return {"data": {"viewer": {"login": "me"}, "search": {"nodes": [node]}}}


def _rows(sessions=(), running=(), clone="/c/r"):
    return pr_rows(_payload(_node(rollup="FAILURE")), sessions, list(running), lambda _: clone)


LINKED = Session("s1", "t", "/w/d", "main", ("u",), (), 1.0)


def test_pr_linked_to_a_running_session_attaches_to_it():
    running = Row(4, "l", "attach", "n", "/w/d", "|d:@1.%1", "s1")
    row = _rows([LINKED], [running])[0]
    assert (row.action, row.target, row.rank) == ("attach", "|d:@1.%1", 2)


def test_pr_linked_to_a_stopped_session_resumes_it():
    row = _rows([LINKED])[0]
    assert (row.action, row.target, row.cwd) == ("resume", "s1", "/w/d")


def test_unlinked_pr_lands_in_the_clone_and_without_one_does_nothing():
    assert [(r.action, r.target, r.cwd) for r in _rows()] == [("land", "u", "/c/r")]
    assert _rows(clone=None)[0].action == "none"


def test_empty_payload_gives_no_rows():
    assert pr_rows({}, [], [], lambda _: None) == []


def test_fetch_returns_none_when_gh_is_missing():
    def missing(*_, **__):
        raise FileNotFoundError

    assert fetch(missing) is None


@pytest.mark.parametrize("code,out", [(1, ""), (0, "junk"), (0, '{"errors": []}')])
def test_fetch_returns_none_on_a_failed_or_unreadable_answer(code, out):
    assert fetch(lambda *_, **__: subprocess.CompletedProcess([], code, out, "")) is None


def test_unreadable_cache_is_empty_and_stale(tmp_path):
    assert read_cache(tmp_path / "none.json", now=0) == ({}, True)


def test_cache_goes_stale_after_the_ttl(tmp_path):
    path = tmp_path / "prs.json"
    path.write_text(json.dumps({"data": {}}))
    os.utime(path, (100, 100))
    assert read_cache(path, now=399) == ({"data": {}}, False)
    assert read_cache(path, now=401) == ({"data": {}}, True)


def test_clone_is_matched_by_the_owner_and_name_of_a_remote(tmp_path):
    for group, url in (("a", "https://github.com/other/r.git"), ("b", "git@github.com:o/r.git")):
        repo = tmp_path / group / "r"
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", url], check=True)
    assert clone_of("o/r", tmp_path) == str(tmp_path / "b" / "r")
    assert clone_of("o/none", tmp_path) is None


def test_a_cache_older_than_a_day_is_dropped(tmp_path):
    path = tmp_path / "prs.json"
    path.write_text(json.dumps({"data": {}}))
    os.utime(path, (100, 100))
    assert read_cache(path, now=100 + 86399) == ({"data": {}}, True)
    assert read_cache(path, now=100 + 86401) == ({}, True)
