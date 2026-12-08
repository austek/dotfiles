import json
import shutil
import subprocess
import sys
import time

import pytest
from hook_support import HOOKS, load_hook

stall = load_hook("api_stall.py")
MARKER = "API Error: The response stopped arriving. The response above may be incomplete."
RULE = "─" * 20


def failure(uuid="f1", **extra):
    return json.dumps({"type": "assistant", "uuid": uuid, "isApiErrorMessage": True,
                       "message": {"content": [{"type": "text", "text": MARKER}]}, **extra})


def reply(stop_reason):
    return json.dumps({"type": "assistant", "message": {"stop_reason": stop_reason, "content": []}})


PROMPT = json.dumps({"type": "user", "message": {"content": "retry"}})


def screen(prompt_line, footer="? for shortcuts"):
    return f"output\n{RULE}\n{prompt_line}\n{RULE}\n{footer}"


def test_matches_marker_only():
    assert stall.is_stall({"last_assistant_message": MARKER})
    assert not stall.is_stall({"last_assistant_message": "API Error: Rate limit reached"})
    assert not stall.is_stall({})


def test_record_has_no_message_text():
    entry = stall.record({"session_id": "s", "last_assistant_message": MARKER},
                         {"interface": "eth0", "connection": "home"}, "2026-12-08T00:00:00+00:00")
    assert set(entry) == {"time", "session_id", "cwd", "transcript_path", "error", "interface", "connection"}
    assert MARKER not in json.dumps(entry)


def run(tmp_path, text):
    env = {"HOME": str(tmp_path), "PATH": "/usr/sbin:/usr/bin:/bin"}
    done = subprocess.run([sys.executable, "-I", "-B", str(HOOKS / "api_stall.py")], input=text,
                          capture_output=True, text=True, env=env, timeout=5, check=False)
    return done.returncode, tmp_path / ".local/state/dotfiles/api-stalls.jsonl"


@pytest.mark.parametrize("text", ["not json", "[]", "{}"])
def test_unusable_input_exits_zero_without_logging(tmp_path, text):
    code, log = run(tmp_path, text)
    assert code == 0 and not log.exists()


def test_failure_is_logged_privately(tmp_path):
    code, log = run(tmp_path, json.dumps({"session_id": "s", "last_assistant_message": MARKER}))
    assert code == 0
    assert json.loads(log.read_text())["session_id"] == "s"
    assert log.stat().st_mode & 0o777 == 0o600


def test_existing_log_is_made_private(tmp_path):
    log = tmp_path / ".local/state/dotfiles/api-stalls.jsonl"
    log.parent.mkdir(parents=True)
    log.touch()
    log.chmod(0o644)
    run(tmp_path, json.dumps({"last_assistant_message": MARKER}))
    assert log.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize(("count", "delay"),[(0, None), (1, 30), (2, 60), (3, 120), (4, None)])
def test_delay_for(count, delay):
    assert stall.delay_for(count) == delay


def test_consecutive_stalls_resets_only_on_a_completed_turn():
    assert stall.consecutive_stalls([failure(), PROMPT, reply("end_turn"), PROMPT, failure()]) == 1
    assert stall.consecutive_stalls([failure(), PROMPT, reply("tool_use"), failure()]) == 2


def test_partial_output_logged_as_end_turn_does_not_reset_the_cap():
    stalled = [PROMPT, reply("end_turn"), failure()]
    assert stall.consecutive_stalls(stalled * 4) == 4


@pytest.mark.parametrize("text", [
    f"docs say esc to interrupt\n{screen('❯ ')}",
])
def test_busy_hint_in_the_conversation_is_ignored(text):
    assert stall.input_empty(text)


@pytest.mark.parametrize(("stat", "front"), [
    ("7 (claude) S 1 7 7 34816 7 0", True),
    ("7 (claude) T 1 7 7 34816 99 0", False),
    ("7 (claude) T 1 7 7 34816 7 0", False),
    ("7 (claude) t 1 7 7 34816 7 0", False),
    ("", False),
])
def test_in_foreground(stat, front):
    assert stall.in_foreground(stat) is front


def test_unwritable_log_still_exits_zero(tmp_path):
    (tmp_path / ".local").write_text("a file where the directory should be")
    code, _ = run(tmp_path, json.dumps({"last_assistant_message": MARKER}))
    assert code == 0


def test_consecutive_stalls_skips_sidechains_and_bad_lines():
    assert stall.consecutive_stalls([failure(isSidechain=True), "{truncated", "[1]", failure()]) == 1


def test_prompted_since():
    assert not stall.prompted_since([PROMPT, failure("f1")], "f1")
    assert stall.prompted_since([failure("f1"), PROMPT], "f1")
    assert stall.prompted_since([failure("f1")], "missing")


@pytest.mark.parametrize(("text", "empty"), [
    (screen("❯ "), True),
    (screen("❯\xa0"), True),
    (screen("❯ fix the"), False),
    (screen("❯ \n  second line"), False),
    (screen("❯ ", "esc to interrupt"), False),
    ("$ ", False),
    ("", False),
])
def test_input_empty(text, empty):
    assert stall.input_empty(text) is empty


def test_descends_from():
    assert stall.descends_from(30, 10, {30: 20, 20: 10, 10: 1})
    assert not stall.descends_from(30, 10, {30: 1})
    assert not stall.descends_from(30, 10, {})


def test_only_a_main_session_in_tmux_is_retried():
    payload = {"transcript_path": "/t.jsonl"}
    assert stall.can_retry(payload, {"TMUX_PANE": "%1"})
    assert not stall.can_retry(payload, {})
    assert not stall.can_retry({**payload, "agent_id": "a1"}, {"TMUX_PANE": "%1"})
    assert not stall.can_retry({}, {"TMUX_PANE": "%1"})


FAKE_PROMPT = """
import sys, threading, time
print("{rule}\\n\\u276f {typed}\\n{rule}\\n\\x1b[2A\\x1b[{column}G", end="", flush=True)
def spin():
    for tick in range(100):
        print("\\x1b7\\x1b[10;1Hworking", tick, "\\x1b8", end="", flush=True)
        time.sleep(0.2)
if {busy}:
    threading.Thread(target=spin, daemon=True).start()
open(sys.argv[1], "w").write(sys.stdin.readline())
"""


def wait_for(ready, seconds=10):
    deadline = time.monotonic() + seconds
    while not ready():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.05)


@pytest.mark.skipif(not shutil.which("tmux"), reason="tmux not installed")
@pytest.mark.parametrize(("typed", "column", "busy", "scrolled", "sent"), [
    ("", 3, False, False, True),
    ("half typed", 13, False, False, False),
    ("", 3, True, False, False),
    ("", 3, False, True, False),
    ("", 8, False, False, False),
])
def test_send_retry_only_into_an_idle_empty_prompt(tmp_path, typed, column, busy, scrolled, sent):
    got, script = tmp_path / "got", tmp_path / "prompt.py"
    script.write_text(FAKE_PROMPT.format(rule=RULE, typed=typed, column=column, busy=busy))
    tmux = ["tmux", "-S", str(tmp_path / "s")]
    subprocess.run([*tmux, "-f", "/dev/null", "new-session", "-d", "-x", "80", "-y", "20",
                    f"{sys.executable} {script} {got}; sleep 5"], check=True)
    shown = "working" if busy else "❯"
    try:
        wait_for(lambda: shown in stall.output_of(*tmux, "capture-pane", "-p", "-t", "%0"))
        if scrolled:
            subprocess.run([*tmux, "copy-mode", "-t", "%0"], check=True)
        assert stall.send_retry("%0", tmux) is sent
        if sent:
            wait_for(lambda: got.exists() and got.read_text() == "retry\n")
        assert (got.exists() and got.read_text() != "") is sent
    finally:
        subprocess.run([*tmux, "kill-server"], check=False)
