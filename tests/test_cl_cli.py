import json
import os
import shlex
import socket
import subprocess
import sys
import time
from pathlib import Path

import cl_cli
import pytest

HELPER = Path(__file__).resolve().parent.parent / "bin" / "cl-helper"


def _stub(tmp_path, name, body):
    path = tmp_path / "stubs" / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)


@pytest.fixture(autouse=True)
def _no_real_gh(tmp_path):
    _stub(tmp_path, "gh", "exit 1")


def _env(tmp_path):
    return {
        **os.environ, "HOME": str(tmp_path), "PATH": f"{tmp_path / 'stubs'}:{os.environ['PATH']}",
        "XDG_RUNTIME_DIR": str(tmp_path / "run"), "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "WORKSPACE_ROOT": str(tmp_path / "ws"),
    }


def _run(tmp_path, *args):
    command = [sys.executable, str(HELPER), *args]
    return subprocess.run(command, env=_env(tmp_path), capture_output=True, text=True, timeout=30, check=False)


def _transcript(tmp_path, session_id="s-old", title="old work"):
    folder = tmp_path / ".claude" / "projects" / "-w-d"
    folder.mkdir(parents=True, exist_ok=True)
    lines = [{"type": "user", "cwd": "/w/d", "message": {"content": "hi"}},
             {"type": "custom-title", "customTitle": title}]
    (folder / f"{session_id}.jsonl").write_text("".join(json.dumps(line) + "\n" for line in lines))


def _agent(**values):
    return {"pid": os.getpid(), "sessionId": "s-run", "cwd": "/w/d", "name": "run", "status": "idle",
            "startedAt": 1, **values}


def _claude(tmp_path, *agents):
    _stub(tmp_path, "claude", f"echo {shlex.quote(json.dumps(list(agents)))}")


def _rows(result):
    return [line.split("\t") for line in result.stdout.splitlines()]


def _cache(tmp_path, age):
    path = tmp_path / "cache" / "dotfiles" / "cl" / "prs.json"
    path.parent.mkdir(parents=True)
    node = {"url": "u", "number": 7, "title": "fix", "repository": {"nameWithOwner": "o/r"},
            "reviewDecision": "CHANGES_REQUESTED"}
    path.write_text(json.dumps({"data": {"viewer": {"login": "me"}, "search": {"nodes": [node]}}}))
    os.utime(path, (time.time() - age,) * 2)
    return path


def test_rows_are_ordered_by_rank(tmp_path):
    _transcript(tmp_path)
    _cache(tmp_path, age=0)
    _claude(tmp_path, _agent(status="busy"), _agent(sessionId="s-ask", status="waiting", startedAt=0))
    _stub(tmp_path, "tmux", f"echo '{os.getppid()} main:@1.%1'")
    rows = _rows(_run(tmp_path, "rows", "--with-stopped"))
    assert [row[0].split()[0] for row in rows] == ["ASKS", "PR", "busy", "old"]
    assert rows[0][1:5:3] == ["attach", "|main:@1.%1"]


def test_bad_agents_output_still_lists_stopped_sessions(tmp_path):
    _transcript(tmp_path)
    _stub(tmp_path, "claude", "echo junk")
    _stub(tmp_path, "tmux", "exit 1")
    _stub(tmp_path, "gh", "exit 1")
    result = _run(tmp_path, "rows", "--with-stopped")
    assert result.returncode == 0
    assert [row[4] for row in _rows(result)] == ["", "s-old"]
    assert "claude agents" in result.stderr


@pytest.mark.parametrize(("args", "actions"), [((), ["none"]), (("--running",), [])])
def test_stale_cache_is_used_and_refreshed_in_the_background(tmp_path, args, actions):
    _cache(tmp_path, age=3600)
    _claude(tmp_path)
    _stub(tmp_path, "tmux", "exit 1")
    _stub(tmp_path, "gh", f"touch {tmp_path / 'asked'}; sleep 5")
    started = time.monotonic()
    result = _run(tmp_path, "rows", *args)
    assert time.monotonic() - started < 3
    assert [row[1] for row in _rows(result)] == actions
    while not (tmp_path / "asked").exists() and time.monotonic() - started < 5:
        time.sleep(0.05)
    assert (tmp_path / "asked").exists()


def test_sessions_are_listed_when_the_refresh_cannot_start(tmp_path, monkeypatch, capsys):
    real_popen = subprocess.Popen

    def popen(command, *args, **kwargs):
        if "refresh-prs" in command:
            raise OSError("cannot start")
        return real_popen(command, *args, **kwargs)

    _claude(tmp_path, _agent())
    _stub(tmp_path, "tmux", "exit 1")
    for key, value in _env(tmp_path).items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(subprocess, "Popen", popen)
    assert cl_cli.main(["rows", "--running"]) == 0
    assert "s-run" in capsys.readouterr().out


def test_refresh_prs_replaces_the_cache(tmp_path):
    path = _cache(tmp_path, age=3600)
    _stub(tmp_path, "gh", "echo '{\"data\": {\"new\": 1}}'")
    assert _run(tmp_path, "refresh-prs").returncode == 0
    assert json.loads(path.read_text()) == {"data": {"new": 1}}
    assert [p.name for p in path.parent.iterdir()] == ["prs.json"]


def test_failed_refresh_keeps_the_old_cache(tmp_path):
    path = _cache(tmp_path, age=3600)
    before = path.read_text()
    _stub(tmp_path, "gh", "exit 1")
    assert _run(tmp_path, "refresh-prs").returncode == 1
    assert path.read_text() == before


def test_foothold_socket_panes_are_listed(tmp_path):
    folder = tmp_path / "run" / "claude-foothold"
    folder.mkdir(parents=True)
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(folder / "fh"))
        _claude(tmp_path, _agent())
        _stub(tmp_path, "tmux", f'[ "$1" = -S ] && echo "{os.getppid()} fh:@1.%2" || exit 1')
        rows = _rows(_run(tmp_path, "rows", "--running"))
    assert [row[4] for row in rows] == [f"{folder / 'fh'}|fh:@1.%2"]


def test_default_server_is_listed_from_inside_another_one(tmp_path, monkeypatch):
    monkeypatch.setenv("TMUX", "/elsewhere,1,0")
    _claude(tmp_path, _agent())
    _stub(tmp_path, "tmux", f'[ -z "$TMUX" ] && echo "{os.getppid()} main:@1.%1" || exit 1')
    assert [row[4] for row in _rows(_run(tmp_path, "rows", "--running"))] == ["|main:@1.%1"]


def test_words_and_all_select_stopped_sessions(tmp_path):
    for number in range(22):
        _transcript(tmp_path, f"s{number}", f"job {number}")
    _claude(tmp_path)
    assert len(_rows(_run(tmp_path, "rows", "--stopped"))) == 20
    assert len(_rows(_run(tmp_path, "rows", "--stopped", "--all"))) == 22
    assert [row[4] for row in _rows(_run(tmp_path, "rows", "--stopped", "JOB", "21"))] == ["s21"]


def _old_titles(tmp_path):
    return [row[2] for row in _rows(_run(tmp_path, "rows", "--stopped"))]


def test_unchanged_transcripts_are_not_parsed_again(tmp_path):
    _transcript(tmp_path, title="first")
    _claude(tmp_path)
    path = tmp_path / ".claude" / "projects" / "-w-d" / "s-old.jsonl"
    assert _old_titles(tmp_path) == ["first"]
    before = path.stat()
    _transcript(tmp_path, title="other")
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    assert _old_titles(tmp_path) == ["first"]
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns + 1))
    assert _old_titles(tmp_path) == ["other"]


def test_session_cache_is_private_and_rebuilt_when_unreadable(tmp_path):
    _transcript(tmp_path, title="first")
    _claude(tmp_path)
    cache = tmp_path / "cache" / "dotfiles" / "cl" / "sessions.json"
    _old_titles(tmp_path)
    assert cache.stat().st_mode & 0o777 == 0o600
    for junk in ("junk", "[]", '{"x": 1}'):
        cache.write_text(junk)
        assert _old_titles(tmp_path) == ["first"]


def test_many_new_transcripts_are_all_listed(tmp_path):
    for number in range(30):
        _transcript(tmp_path, f"s{number}", f"job {number}")
    _claude(tmp_path)
    assert len(_rows(_run(tmp_path, "rows", "--stopped", "--all"))) == 30


@pytest.mark.parametrize("agents", ["echo junk", "exit 1"])
def test_unknown_running_state_never_offers_a_plain_resume(tmp_path, agents):
    _transcript(tmp_path)
    _stub(tmp_path, "claude", agents)
    _stub(tmp_path, "tmux", "exit 1")
    _stub(tmp_path, "gh", "exit 1")
    row = _rows(_run(tmp_path, "rows", "--with-stopped"))[1]
    assert row[1] == "ask"
    assert "may be running" in row[0]


@pytest.mark.parametrize("bad", [{"pid": "7"}, {"status": ["idle"]}, {"startedAt": "now"}, {"name": "a\ud800b"}])
def test_a_malformed_running_session_is_still_listed(tmp_path, bad):
    _claude(tmp_path, _agent(**bad), _agent(sessionId="s-two"))
    _stub(tmp_path, "tmux", "exit 1")
    _stub(tmp_path, "gh", "exit 1")
    result = _run(tmp_path, "rows", "--running")
    assert result.returncode == 0, result.stderr
    assert len(_rows(result)) == 2


@pytest.mark.parametrize("cached", ["[]", '{"data": []}', '{"data": {"search": {"nodes": [{"number": 1}, 5]}}}'])
def test_a_malformed_pull_request_cache_is_ignored(tmp_path, cached):
    _cache(tmp_path, age=0).write_text(cached)
    _claude(tmp_path)
    result = _run(tmp_path, "rows")
    assert (result.returncode, result.stdout) == (0, ""), result.stderr


@pytest.mark.parametrize(("session", "code"), [("s-run", 0), ("s-old", 1)])
def test_running_tells_whether_a_session_has_a_process(tmp_path, session, code):
    _claude(tmp_path, _agent())
    result = _run(tmp_path, "running", session)
    assert (result.returncode, result.stdout) == (code, ""), result.stderr


def test_running_says_when_it_cannot_tell(tmp_path):
    _stub(tmp_path, "claude", "exit 1")
    assert _run(tmp_path, "running", "s-run").returncode == 2


def test_a_session_cache_that_cannot_be_written_still_lists(tmp_path):
    _transcript(tmp_path)
    (tmp_path / "cache" / "dotfiles" / "cl" / "sessions.json").mkdir(parents=True)
    _claude(tmp_path)
    result = _run(tmp_path, "rows", "--stopped")
    assert result.returncode == 0, result.stderr
    assert [row[4] for row in _rows(result)] == ["s-old"]


def test_control_characters_never_reach_the_terminal(tmp_path):
    _transcript(tmp_path, title="a\u001b]0;x\u0007\u009bb")
    _claude(tmp_path)
    label = _rows(_run(tmp_path, "rows", "--stopped"))[0][0]
    assert label.startswith("old")
    assert not [c for c in label if ord(c) < 32 or 127 <= ord(c) < 160]


@pytest.mark.parametrize("args", [(), ("nomatch",)])
def test_unknown_running_state_is_listed_as_a_warning(tmp_path, args):
    _stub(tmp_path, "claude", "exit 1")
    _stub(tmp_path, "tmux", "exit 1")
    _stub(tmp_path, "gh", "exit 1")
    first = _rows(_run(tmp_path, "rows", *args))[0]
    assert first[1] == "warn"
    assert "running sessions" in first[0]


def test_old_sessions_are_listed_only_on_request(tmp_path):
    _transcript(tmp_path)
    _claude(tmp_path, _agent(status="busy"))
    _stub(tmp_path, "tmux", "exit 1")
    _stub(tmp_path, "gh", "exit 1")
    assert [row[0].split()[0] for row in _rows(_run(tmp_path, "rows"))] == ["busy"]
    assert [row[0].split()[0] for row in _rows(_run(tmp_path, "rows", "--stopped"))] == ["old"]
    assert [row[0].split()[0] for row in _rows(_run(tmp_path, "rows", "--with-stopped"))] == ["busy", "old"]


@pytest.mark.parametrize(("reply", "warned"), [("echo []", False), ("exit 1", True)])
def test_the_header_is_one_row_that_carries_any_warning(tmp_path, reply, warned):
    _stub(tmp_path, "claude", reply)
    _stub(tmp_path, "tmux", "exit 1")
    _stub(tmp_path, "gh", "exit 1")
    rows = _rows(_run(tmp_path, "rows", "--header", "keys here"))
    assert len(rows) == 1
    assert rows[0][1] == "warn"
    assert rows[0][0].endswith("keys here")
    assert ("running sessions" in rows[0][0]) is warned
