"""StopFailure hook: log a stalled response stream and retry the tmux session that hit it."""
import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

MARKER = "The response stopped arriving"
PROMPT = "retry"
DELAYS = (30, 60, 120)
LOG = ".local/state/dotfiles/api-stalls.jsonl"
SETTLE = 2
STILL = 1.5


def is_stall(payload):
    return MARKER in str(payload.get("last_assistant_message", ""))


def record(payload, net, now):
    kept = ("session_id", "cwd", "transcript_path", "error")
    return {"time": now, **{key: payload.get(key) for key in kept}, **net}


def output_of(*command):
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=2, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def network():
    route = output_of("ip", "-o", "route", "show", "default").split()
    interface = route[route.index("dev") + 1] if "dev" in route else None
    active = output_of("nmcli", "-t", "-f", "NAME,DEVICE", "connection", "show", "--active")
    names = dict(line.rsplit(":", 1)[::-1] for line in active.splitlines() if ":" in line)
    return {"interface": interface, "connection": names.get(interface)}


def append_log(entry):
    path = Path.home() / LOG
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(descriptor, "a") as log:
        # The mode passed to os.open applies only when it creates the file.
        os.fchmod(descriptor, 0o600)
        log.write(json.dumps(entry) + "\n")


def main_chain(lines):
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and not entry.get("isSidechain"):
            yield entry


def is_failure(entry):
    return bool(entry.get("isApiErrorMessage")) and MARKER in json.dumps(entry.get("message"))


def completed_turn(entry):
    if entry.get("type") != "assistant" or entry.get("isApiErrorMessage"):
        return False
    return (entry.get("message") or {}).get("stop_reason") == "end_turn"


def consecutive_stalls(lines):
    count, completed = 0, False
    for entry in main_chain(lines):
        if is_failure(entry):
            # Partial output is also logged as end_turn, directly before its failure.
            count, completed = count + 1, False
        elif completed_turn(entry):
            completed = True
        elif completed and entry.get("type") == "user":
            count, completed = 0, False
    return count


def last_failure(lines):
    found = [entry.get("uuid") for entry in main_chain(lines) if is_failure(entry)]
    return found[-1] if found else None


def prompted_since(lines, failure_uuid):
    """Return True if a prompt follows the failure, or the failure is absent, so nothing is sent."""
    seen = False
    for entry in main_chain(lines):
        if seen and entry.get("type") == "user":
            return True
        seen = seen or entry.get("uuid") == failure_uuid
    return not seen


def delay_for(count):
    return DELAYS[count - 1] if 0 < count <= len(DELAYS) else None


def input_box(screen):
    lines = screen.splitlines()
    rules = [index for index, line in enumerate(lines) if line.startswith("───")]
    # These rules, glyph and hint are Claude Code's TUI; if it changes them, nothing is retried.
    if len(rules) < 2 or "esc to interrupt" in "\n".join(lines[rules[-1]:]):
        return None
    box = lines[rules[-2] + 1:rules[-1]]
    return box[0].replace("\xa0", " ").rstrip() if len(box) == 1 else None


def input_empty(screen):
    return input_box(screen) == "❯"


def descends_from(pid, ancestor, parents):
    seen = set()
    while pid in parents and pid not in seen:
        seen.add(pid)
        pid = parents[pid]
        if pid == ancestor:
            return True
    return False


def process_parents():
    parents = {}
    for stat in Path("/proc").glob("[0-9]*/stat"):
        try:
            parents[int(stat.parent.name)] = int(stat.read_text().rpartition(")")[2].split()[1])
        except (OSError, ValueError, IndexError):
            continue
    return parents


def claude_pid():
    parents, pid = process_parents(), os.getpid()
    while pid in parents:
        pid = parents[pid]
        try:
            if Path(f"/proc/{pid}/comm").read_text().strip() == "claude":
                return pid
        except OSError:
            break
    return None


def idle_prompt(pane, tmux):
    if output_of(*tmux, "display-message", "-p", "-t", pane, "#{pane_in_mode}").strip() != "0":
        return False
    first = output_of(*tmux, "capture-pane", "-p", "-t", pane)
    time.sleep(STILL)
    # A busy session redraws its spinner and timer, whatever the footer says.
    return input_empty(first) and output_of(*tmux, "capture-pane", "-p", "-t", pane) == first


def in_foreground(stat):
    fields = stat.rpartition(")")[2].split()
    if len(fields) <= 5 or fields[0] in ("T", "t"):
        return False
    process_group, terminal_group = fields[2], fields[5]
    return process_group == terminal_group


def holds_only_prompt(pane, tmux):
    # Enter submits the whole box, including anything typed since the idle check.
    for _ in range(10):
        time.sleep(0.2)
        if input_box(output_of(*tmux, "capture-pane", "-p", "-t", pane)) == f"❯ {PROMPT}":
            return True
    return False


def send_retry(pane, tmux=("tmux",)):
    if not idle_prompt(pane, tmux):
        return False
    output_of(*tmux, "send-keys", "-t", pane, "-l", PROMPT)
    if not holds_only_prompt(pane, tmux):
        return False
    output_of(*tmux, "send-keys", "-t", pane, "Enter")
    return True


def still_in_pane(pid, pane):
    pane_pid = output_of("tmux", "display-message", "-p", "-t", pane, "#{pane_pid}").strip()
    if not pane_pid.isdigit():
        return False
    return pid == int(pane_pid) or descends_from(pid, int(pane_pid), process_parents())


def read_lines(path):
    try:
        return Path(path).read_text(errors="replace").splitlines()
    except OSError:
        return []


def retry_later(transcript, pane, pid):
    time.sleep(SETTLE)
    lines = read_lines(transcript)
    failed, delay = last_failure(lines), delay_for(consecutive_stalls(lines))
    if failed is None or delay is None:
        return
    time.sleep(delay - SETTLE)
    lines = read_lines(transcript)
    unchanged = last_failure(lines) == failed and not prompted_since(lines, failed)
    if unchanged and still_in_pane(pid, pane) and in_foreground("\n".join(read_lines(f"/proc/{pid}/stat"))):
        send_retry(pane)


def can_retry(payload, environ):
    return bool(environ.get("TMUX_PANE") and payload.get("transcript_path") and not payload.get("agent_id"))


def spawn_retry(payload):
    pid = claude_pid()
    if pid is None or not can_retry(payload, os.environ):
        return
    command = [sys.executable, "-I", "-B", __file__, "--retry",
               payload["transcript_path"], os.environ["TMUX_PANE"], str(pid)]
    subprocess.Popen(command, start_new_session=True, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def handle(text):
    try:
        payload = json.loads(text)
    except ValueError:
        return
    if not isinstance(payload, dict) or not is_stall(payload):
        return
    try:
        append_log(record(payload, network(), datetime.now(UTC).isoformat()))
    except OSError as error:
        print(f"api_stall: not logged: {error}", file=sys.stderr)
    spawn_retry(payload)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--retry"]:
        retry_later(sys.argv[2], sys.argv[3], int(sys.argv[4]))
    else:
        handle(sys.stdin.read())
