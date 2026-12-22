import json
import os
import pty
import select
import shlex
import shutil
import stat
import subprocess
import time
from pathlib import Path

import pytest

FUNCTIONS = Path(__file__).resolve().parent.parent / "zsh" / ".config" / "zsh" / "functions"
REPO_BIN = Path(__file__).resolve().parent.parent / "bin"

pytestmark = pytest.mark.skipif(shutil.which("zsh") is None, reason="zsh not installed")


def _stub(bin_dir: Path, name: str, body: str) -> None:
    path = bin_dir / name
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)


def _run(tmp_path: Path, script: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    full_env = {
        "PATH": f"{bin_dir}:{REPO_BIN}:{os.environ['PATH']}",
        "HOME": str(tmp_path / "home"),
        "LOG": str(tmp_path / "log"),
        **(env or {}),
    }
    (tmp_path / "home").mkdir(exist_ok=True)
    setup = f"fpath=({FUNCTIONS} $fpath); autoload -Uz {FUNCTIONS}/*(:t)\n"
    return subprocess.run(
        ["zsh", "-f", "-c", setup + script], capture_output=True, text=True, env=full_env, timeout=30, check=False
    )


def _log(tmp_path: Path) -> list[str]:
    log = tmp_path / "log"
    return log.read_text().splitlines() if log.exists() else []


def _claude_stub(tmp_path: Path, extra: str = "") -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    _stub(bin_dir, "claude", f'echo "claude $*" >> "$LOG"\n{extra}')


def test_claude_with_enables_then_reverts_on_normal_exit(tmp_path):
    _claude_stub(tmp_path)
    result = _run(tmp_path, "_claude_with sonarqube -- --resume")
    assert result.returncode == 0
    lines = _log(tmp_path)
    assert lines[0].startswith("claude mcp add sonarqube")
    assert lines[1] == "claude --resume"
    assert lines[2] == "claude mcp remove sonarqube -s local"


def test_claude_with_reverts_when_shell_receives_sigterm(tmp_path):
    _claude_stub(tmp_path, 'case "$1" in mcp) ;; *) kill -TERM $PPID; sleep 0.3 ;; esac')
    result = _run(tmp_path, "_claude_with sonarqube")
    assert "claude mcp remove sonarqube -s local" in _log(tmp_path)
    assert result.returncode == 143


def test_claude_with_skips_entry_when_secret_missing(tmp_path):
    _claude_stub(tmp_path)
    result = _run(tmp_path, "_claude_with coralogix", env={"CORALOGIX_API_KEY": ""})
    assert result.returncode == 1
    assert "$CORALOGIX_API_KEY is not set" in result.stderr
    assert _log(tmp_path) == []


def test_claude_with_rejects_unknown_name(tmp_path):
    _claude_stub(tmp_path)
    result = _run(tmp_path, "_claude_with nope")
    assert result.returncode == 1
    assert "no restore entry for 'nope'" in result.stderr


def test_claude_tmux_runs_command_directly_inside_tmux(tmp_path):
    result = _run(tmp_path, "_claude_tmux label print -r -- hello", env={"TMUX": "/tmp/x,1,0"})
    assert result.returncode == 0
    assert result.stdout.strip() == "hello"


def test_claude_tmux_runs_command_directly_without_tty(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _stub(bin_dir, "tmux", 'echo tmux >> "$LOG"')
    result = _run(tmp_path, "_claude_tmux label print -r -- hello")
    assert result.stdout.strip() == "hello"
    assert _log(tmp_path) == []


def _run_on_pty(cwd: Path, script: str, env: dict[str, str], timeout: float = 20) -> tuple[int, str]:
    master, slave = pty.openpty()
    setup = f"fpath=({FUNCTIONS} $fpath); autoload -Uz {FUNCTIONS}/*(:t)\n"
    proc = subprocess.Popen(
        ["zsh", "-f", "-c", setup + script],
        stdin=slave, stdout=slave, stderr=slave, env=env, cwd=cwd, start_new_session=True,
    )
    os.close(slave)
    chunks: list[bytes] = []
    deadline = time.monotonic() + timeout
    try:
        while time.monotonic() < deadline:
            if not select.select([master], [], [], 0.2)[0]:
                if proc.poll() is not None:
                    break
                continue
            try:
                chunk = os.read(master, 4096)
            except OSError:
                break
            if not chunk:
                break
            chunks.append(chunk)
        returncode = proc.wait(timeout=max(deadline - time.monotonic(), 1))
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise
    finally:
        os.close(master)
    return returncode, b"".join(chunks).decode(errors="replace")


def _tmux_env(tmp_path: Path, runtime: bool = True) -> dict[str, str]:
    for name in ("tmux", "run", "home"):
        (tmp_path / name).mkdir(mode=0o700, exist_ok=True)
    env = {**os.environ, "HOME": str(tmp_path / "home"), "TMUX_TMPDIR": str(tmp_path / "tmux"), "TERM": "xterm"}
    env.pop("TMUX", None)
    env.pop("DOTFILES_CLAUDE_ACCOUNT", None)
    env.pop("XDG_RUNTIME_DIR", None)
    if runtime:
        env["XDG_RUNTIME_DIR"] = str(tmp_path / "run")
    return env


def _claude_tmux_on_pty(tmp_path: Path, script: str, env: dict[str, str], cwd: Path | None = None) -> tuple[int, str]:
    try:
        return _run_on_pty(cwd or tmp_path, script, env)
    finally:
        subprocess.run(["tmux", "kill-server"], env=env, check=False, timeout=10)


def _after_restore(output: str) -> str:
    assert "\x1b[?1049l" in output
    return output.rsplit("\x1b[?1049l", 1)[-1]


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")
def test_claude_tmux_prints_the_exit_output_after_tmux_restores_the_screen(tmp_path):
    env = _tmux_env(tmp_path)
    returncode, output = _claude_tmux_on_pty(tmp_path, "_claude_tmux label sh -c 'echo EXIT-MARKER'", env)
    assert returncode == 0
    assert "EXIT-MARKER" in _after_restore(output)
    assert list((tmp_path / "run").iterdir()) == []


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")
def test_claude_tmux_prints_nothing_extra_without_a_runtime_dir(tmp_path):
    env = _tmux_env(tmp_path, runtime=False)
    returncode, output = _claude_tmux_on_pty(tmp_path, "_claude_tmux label sh -c 'echo EXIT-MARKER'", env)
    assert returncode == 0
    assert "EXIT-MARKER" not in _after_restore(output)


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")
def test_claude_tmux_leaves_no_capture_when_the_command_exits_while_detached(tmp_path):
    env = _tmux_env(tmp_path)
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    session = "work-label"
    script = (
        f"( repeat 100 {{ [[ $(tmux display-message -p -t \"={session}:\" '#{{session_attached}}' 2>/dev/null) == 1 ]] && break; sleep 0.1 }}\n"
        f"  tmux detach-client -s \"={session}\" ) &\n"
        "_claude_tmux label sh -c 'echo DETACHED-MARKER; sleep 2'\n"
        f"repeat 100 {{ tmux has-session -t \"={session}\" 2>/dev/null || break; sleep 0.1 }}\n"
        f"if tmux has-session -t \"={session}\" 2>/dev/null; then exit 9; fi"
    )
    returncode, output = _claude_tmux_on_pty(tmp_path, script, env, cwd=work_dir)
    assert returncode == 0
    assert "detached" in output
    assert "DETACHED-MARKER" not in _after_restore(output)
    assert list((tmp_path / "run").iterdir()) == []


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")
def test_claude_tmux_prints_nothing_when_another_window_keeps_the_session_alive(tmp_path):
    env = _tmux_env(tmp_path)
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    session = "work-label"
    script = (
        f"( repeat 100 {{ [[ $(tmux display-message -p -t \"={session}:\" '#{{session_attached}}' 2>/dev/null) == 1 ]] && break; sleep 0.1 }}\n"
        f"  sleep 1.5; tmux detach-client -s \"={session}\" ) &\n"
        "_claude_tmux label sh -c 'tmux new-window -d \"sleep 30\"; echo WINDOW-MARKER'"
    )
    returncode, output = _claude_tmux_on_pty(tmp_path, script, env, cwd=work_dir)
    assert returncode == 0
    assert "detached" in output
    assert "WINDOW-MARKER" not in _after_restore(output)
    assert list((tmp_path / "run").iterdir()) == []


def _start_and_detach(label: str, session: str, prefix: str = "") -> str:
    attached = f"$(tmux display-message -p -t \"={session}:\" '#{{session_attached}}' 2>/dev/null)"
    return (
        f"( repeat 100 {{ [[ {attached} == 1 ]] && break; sleep 0.1 }}; tmux detach-client -s \"={session}\" ) &\n"
        f"{prefix}_claude_tmux {label} sleep 30\nwait\n"
    )


def _sessions_and_output(tmp_path: Path, script: str) -> tuple[list[str], str]:
    for folder in ("a/work", "b/work"):
        (tmp_path / folder).mkdir(parents=True)
    listing = tmp_path / "sessions"
    script += f"tmux list-sessions -F '#S' >{listing}\n"
    _, output = _claude_tmux_on_pty(tmp_path, script, _tmux_env(tmp_path), cwd=tmp_path / "a" / "work")
    return sorted(listing.read_text().split()), output


def _session_names(tmp_path: Path, script: str) -> list[str]:
    return _sessions_and_output(tmp_path, script)[0]


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")
def test_session_is_named_after_the_folder(tmp_path):
    script = _start_and_detach("main", "work") + _start_and_detach("burst-with-idea-7", "work-burst")
    assert _session_names(tmp_path, script) == ["work", "work-burst"]


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")
def test_same_folder_name_elsewhere_gets_a_suffix(tmp_path):
    script = _start_and_detach("main", "work") + "cd ../../b/work\n" + _start_and_detach("main", "work-2")
    names, output = _sessions_and_output(tmp_path, script)
    assert names == ["work", "work-2"]
    assert "already runs here" not in output


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")
def test_a_detached_session_of_this_folder_and_label_is_named_but_never_reattached(tmp_path):
    script = _start_and_detach("main", "work") + _start_and_detach("main", "work-2") + _session_id_of("work", tmp_path)
    names, output = _sessions_and_output(tmp_path, script)
    assert names == ["work", "work-2"]
    session_id = (tmp_path / "session-id").read_text().strip()
    assert f"tmux session 'work' already runs here, detached; tmux attach -t \\{session_id} returns to it" in output


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")
def test_the_attach_hint_names_the_detached_session_when_its_name_has_a_space(tmp_path):
    script = (
        "mkdir '../my work' && cd '../my work'\n"
        + _start_and_detach("main", "my work")
        + _start_and_detach("main", "my work-2")
        + _session_id_of("my work", tmp_path)
    )
    _, output = _sessions_and_output(tmp_path, script)
    session_id = (tmp_path / "session-id").read_text().strip()
    assert f"tmux session 'my work' already runs here, detached; tmux attach -t \\{session_id} returns to it" in output


def _session_id_of(session: str, tmp_path: Path) -> str:
    return f"tmux display-message -p -t \"={session}:\" '#{{session_id}}' >{tmp_path / 'session-id'}\n"


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")
def test_a_detached_session_with_another_label_is_not_named(tmp_path):
    script = _start_and_detach("main", "work") + _start_and_detach("main-with-idea-7", "work-2")
    names, output = _sessions_and_output(tmp_path, script)
    assert names == ["work", "work-2"]
    assert "already runs here" not in output


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")
def test_a_detached_session_of_another_account_is_not_named(tmp_path):
    script = _start_and_detach("team-with-idea-7", "work-team")
    script += _start_and_detach("team-with-idea-7", "work-team-with-idea-7", "DOTFILES_CLAUDE_ACCOUNT=team-with-idea-7 ")
    names, output = _sessions_and_output(tmp_path, script)
    assert names == ["work-team", "work-team-with-idea-7"]
    assert "already runs here" not in output


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")
def test_an_attached_session_of_this_folder_and_label_is_not_named(tmp_path):
    record = tmp_path / "record"
    pane = (
        f"fpath=({FUNCTIONS}); autoload -Uz {FUNCTIONS}/*(:t); "
        f"print -r -- attached:${{$(_claude_tmux_detached main main)#*:}} >{record}; tmux detach-client; sleep 30"
    )
    script = f"_claude_tmux main zsh -fc {shlex.quote(pane)}\n"
    script += f"print -r -- detached:${{$(_claude_tmux_detached main main)#*:}} >>{record}\n"
    _session_names(tmp_path, script)
    assert record.read_text().split() == ["attached:", "detached:work"]


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")
def test_session_records_its_exact_account(tmp_path):
    record = tmp_path / "account"
    script = _start_and_detach("team-plugins-9", "work-team", "DOTFILES_CLAUDE_ACCOUNT=team-plugins-9 ")
    script = script.replace("work-team", "work-team-plugins-9")
    script += f"tmux show-options -qv -t '=work-team-plugins-9:' @claude_account >{record}\n"
    _session_names(tmp_path, script)
    assert record.read_text().strip() == "team-plugins-9"


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")
def test_a_name_taken_during_the_launch_is_not_attached(tmp_path):
    seen = tmp_path / "seen"
    script = (
        "tmux new-session -d -s work sleep 30\n"
        "tmux set-option -t '=work:' @claude_cwd /elsewhere\n"
        'tmux() { [[ $1 == has-session ]] && return 1; command tmux "$@" }\n'
        "( repeat 50 { [[ $(command tmux list-clients -t =work) ]] && break; sleep 0.1 }\n"
        "  command tmux detach-client -s =work 2>/dev/null ) &\n"
        "_claude_tmux main sleep 30\n"
        f"print -r -- $? $(command tmux show-options -qv -t '=work:' @claude_cwd) >{seen}\nwait\n"
    )
    _session_names(tmp_path, script)
    assert seen.read_text().split() == ["1", "/elsewhere"]


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")
def test_a_launch_that_loses_its_name_takes_the_next_one(tmp_path):
    script = (
        "tmux new-session -d -s work sleep 30\n"
        "tmux() {\n"
        "  if [[ $1 == has-session && ! -e lied ]]; then : >lied; return 1; fi\n"
        '  command tmux "$@"\n'
        "}\n"
    ) + _start_and_detach("main", "work-2")
    assert _session_names(tmp_path, script) == ["work", "work-2"]


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")
def test_a_lost_client_does_not_start_the_command_twice(tmp_path):
    script = (
        "tmux() {\n"
        '  command tmux "$@"\n'
        "  local rc=$?\n"
        "  (( ${+argv[(r)new-session]} )) && return 1\n"
        "  return $rc\n"
        "}\n"
    ) + _start_and_detach("main", "work")
    assert _session_names(tmp_path, script) == ["work"]


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")
def test_the_exit_output_is_printed_after_cl_attaches(tmp_path):
    env = _tmux_env(tmp_path)
    name = tmp_path.name
    detach = _start_and_detach("main", name).replace("sleep 30", "sh -c 'sleep 3; echo EXIT-MARKER'")
    pane = f"$(tmux list-panes -t '={name}:' -F '#S:#{{window_id}}.#{{pane_id}}')"
    returncode, output = _claude_tmux_on_pty(tmp_path, detach + f'_cl_attach "|{pane}"\n', env)
    assert returncode == 0
    assert "EXIT-MARKER" in _after_restore(output)
    assert list((tmp_path / "run").iterdir()) == []


def _claude_home(tmp_path: Path) -> Path:
    claude = tmp_path / "home" / ".claude"
    (claude / "projects").mkdir(parents=True)
    for name in ("settings.json", ".credentials.json", ".hidden"):
        (claude / name).write_text(name)
    (claude / "backups").mkdir()
    return claude


def test_cl_new_burst_runs_claude_with_its_own_config_dir(tmp_path):
    _claude_stub(tmp_path, 'echo "cfg $CLAUDE_CONFIG_DIR" >> "$LOG"')
    _claude_home(tmp_path)
    (tmp_path / "home" / ".claude-burst").mkdir()
    result = _run(tmp_path, "cl new --burst --resume abc")
    assert result.returncode == 0
    assert _log(tmp_path) == ["claude --resume abc", f"cfg {tmp_path / 'home' / '.claude-burst'}"]


def _two_accounts(tmp_path: Path) -> tuple[Path, Path]:
    """A claude stub that logs the account it ran as and saves a session where that account keeps them."""
    _stub(tmp_path / "bin", "claude", (
        'cfg=${CLAUDE_CONFIG_DIR:-$HOME/.claude}\n'
        'echo "$(cat "$cfg/.credentials.json") $1" >> "$LOG"\n'
        'mkdir -p "$cfg/projects/demo" && echo "$1" > "$cfg/projects/demo/$1.jsonl"'
    ))
    main = _claude_home(tmp_path)
    (main / ".credentials.json").write_text("main-login")
    burst = tmp_path / "home" / ".claude-burst"
    burst.mkdir()
    (burst / ".credentials.json").write_text("burst-login")
    return main, burst


def test_main_and_burst_accounts_each_use_their_own_login_in_one_shell(tmp_path):
    (tmp_path / "bin").mkdir()
    _two_accounts(tmp_path)
    script = "cl new one; cl new --burst two; cl new three; print -r -- ${CLAUDE_CONFIG_DIR-unset}"
    result = _run(tmp_path, script)
    assert result.returncode == 0
    assert _log(tmp_path) == ["main-login one", "burst-login two", "main-login three"]
    assert result.stdout.strip() == "unset"


def test_sessions_from_either_account_are_visible_to_the_other(tmp_path):
    (tmp_path / "bin").mkdir()
    main, burst = _two_accounts(tmp_path)
    _run(tmp_path, "cl new from-main; cl new --burst from-burst")
    expected = ["from-burst.jsonl", "from-main.jsonl"]
    assert sorted(p.name for p in (main / "projects/demo").iterdir()) == expected
    assert sorted(p.name for p in (burst / "projects/demo").iterdir()) == expected


def test_a_burst_launch_leaves_the_main_account_untouched(tmp_path):
    (tmp_path / "bin").mkdir()
    main, _ = _two_accounts(tmp_path)
    before ={p.name: p.read_text() for p in main.iterdir() if p.is_file()}
    _run(tmp_path, "cl new --burst")
    assert {p.name: p.read_text() for p in main.iterdir() if p.is_file()} == before
    assert not (main / ".claude.json").exists()


def test_settings_changed_by_an_install_reach_the_burst_account(tmp_path):
    _claude_stub(tmp_path)
    main = _claude_home(tmp_path)
    (tmp_path / "home" / ".claude-burst").mkdir()
    _run(tmp_path, "cl new --burst")
    (main / "settings.json").write_text("regenerated")
    assert (tmp_path / "home/.claude-burst/settings.json").read_text() == "regenerated"


def _env_stub(tmp_path: Path) -> None:
    _claude_stub(
        tmp_path,
        'echo "cfg=${CLAUDE_CONFIG_DIR-unset} otel=${CLAUDE_CODE_ENABLE_TELEMETRY-unset} res=${OTEL_RESOURCE_ATTRIBUTES-unset}" >> "$LOG"',
    )


def _account_dir(tmp_path: Path, name: str) -> Path:
    path = tmp_path / "home" / f".claude-{name}"
    path.mkdir(parents=True)
    return path


def _preset(tmp_path: Path, name: str) -> None:
    state = tmp_path / "home" / ".config" / "dotfiles"
    state.mkdir(parents=True)
    (state / "state.json").write_text(json.dumps({"preset_name": name}))


def test_cl_new_without_flags_runs_the_main_account(tmp_path):
    _env_stub(tmp_path)
    result = _run(tmp_path, "cl new -p hi")
    assert result.returncode == 0
    assert _log(tmp_path) == ["claude -p hi", "cfg=unset otel=unset res=unset"]


def test_an_explicit_main_account_ignores_an_inherited_config_dir(tmp_path):
    _env_stub(tmp_path)
    _run(tmp_path, "cl new --account main -p hi", env={"CLAUDE_CONFIG_DIR": "/elsewhere"})
    assert _log(tmp_path)[1] == "cfg=unset otel=unset res=unset"


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")
def test_an_explicit_main_account_ignores_a_tmux_servers_config_dir(tmp_path):
    _env_stub(tmp_path)
    socket_dir = tmp_path / "tmux"
    socket_dir.mkdir()
    env = {**os.environ, "HOME": str(tmp_path / "home"), "TMUX_TMPDIR": str(socket_dir), "TERM": "xterm"}
    env.pop("TMUX", None)
    for inherited in ("CLAUDE_CONFIG_DIR", "CLAUDE_CODE_ENABLE_TELEMETRY", "OTEL_RESOURCE_ATTRIBUTES"):
        env.pop(inherited, None)
    tmux = ["tmux", "-f", "/dev/null"]
    subprocess.run([*tmux, "new-session", "-d", "-s", "keep", "sleep 60"], env=env, check=True, timeout=10)
    try:
        subprocess.run([*tmux, "set-environment", "-g", "CLAUDE_CONFIG_DIR", "/server"], env=env, check=True, timeout=10)
        master, slave = pty.openpty()
        setup = f"fpath=({FUNCTIONS} $fpath); autoload -Uz {FUNCTIONS}/*(:t)\ncl new --account main"
        env["PATH"] = f"{tmp_path / 'bin'}:{REPO_BIN}:{env['PATH']}"
        env["LOG"] = str(tmp_path / "log")
        (tmp_path / "home").mkdir(exist_ok=True)
        proc = subprocess.Popen(
            ["zsh", "-f", "-c", setup], stdin=slave, stdout=slave, stderr=slave, env=env, start_new_session=True
        )
        os.close(slave)
        try:
            proc.wait(timeout=20)
        finally:
            os.close(master)
    finally:
        subprocess.run([*tmux, "kill-server"], env=env, check=False, timeout=10)
    assert _log(tmp_path)[1] == "cfg=unset otel=unset res=unset"


def test_no_account_flag_keeps_an_inherited_config_dir(tmp_path):
    _env_stub(tmp_path)
    _run(tmp_path, "cl new -p hi", env={"CLAUDE_CONFIG_DIR": "/chrome"})
    assert _log(tmp_path)[1] == "cfg=/chrome otel=unset res=unset"


@pytest.mark.parametrize("flags", ["--account work2", "--account=work2"])
def test_cl_new_account_flag_selects_that_accounts_config_dir(tmp_path, flags):
    _env_stub(tmp_path)
    _claude_home(tmp_path)
    work2 = _account_dir(tmp_path, "work2")
    _run(tmp_path, f"cl new {flags} hi")
    assert _log(tmp_path) == ["claude hi", f"cfg={work2} otel=unset res=unset"]


def test_cl_new_burst_flag_is_the_burst_account(tmp_path):
    _env_stub(tmp_path)
    _claude_home(tmp_path)
    burst = _account_dir(tmp_path, "burst")
    _run(tmp_path, "cl new --burst")
    assert _log(tmp_path)[1].startswith(f"cfg={burst} ")


def test_cl_new_rejects_conflicting_accounts(tmp_path):
    _env_stub(tmp_path)
    result = _run(tmp_path, "cl new --account other --burst")
    assert (result.returncode, _log(tmp_path)) == (2, [])
    assert "conflicting accounts" in result.stderr


@pytest.mark.parametrize("name", ["Bad", "a/b", "-x"])
def test_cl_new_rejects_invalid_account_names(tmp_path, name):
    _env_stub(tmp_path)
    result = _run(tmp_path, f"cl new --account {name}")
    assert (result.returncode, _log(tmp_path)) == (2, [])
    assert "invalid account" in result.stderr


def test_cl_new_does_not_create_an_account_without_a_terminal(tmp_path):
    _env_stub(tmp_path)
    result = _run(tmp_path, "cl new --account fresh")
    assert (result.returncode, _log(tmp_path)) == (1, [])
    assert "does not exist" in result.stderr
    assert not (tmp_path / "home" / ".claude-fresh").exists()


def test_cl_new_passes_everything_after_a_double_dash_untouched(tmp_path):
    _env_stub(tmp_path)
    _claude_home(tmp_path)
    _account_dir(tmp_path, "burst")
    _run(tmp_path, "cl new --burst -- --burst --with x")
    assert _log(tmp_path)[0] == "claude -- --burst --with x"


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq not installed")
@pytest.mark.parametrize(("flags", "account"), [("", "main"), ("--account work2", "work2"), ("--burst", "burst")])
def test_cl_new_labels_telemetry_with_the_account(tmp_path, flags, account):
    _env_stub(tmp_path)
    _claude_home(tmp_path)
    _preset(tmp_path, "homelab")
    for extra in {"work2", "burst"} & {account}:
        _account_dir(tmp_path, extra)
    _run(tmp_path, f"cl new {flags}")
    assert f"otel=1 res=account={account},host=homelab,machine=" in _log(tmp_path)[1]


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq not installed")
def test_cl_new_sends_no_telemetry_on_the_work_preset(tmp_path):
    _env_stub(tmp_path)
    _preset(tmp_path, "work")
    _run(tmp_path, "cl new")
    assert _log(tmp_path)[1] == "cfg=unset otel=unset res=unset"


def _adds(tmp_path: Path) -> list[str]:
    adds = [line for line in _log(tmp_path) if line.startswith("claude mcp add")]
    return [add.split()[3] for add in adds]


def test_cl_new_mcps_saves_the_selection_and_a_bare_mcps_reuses_it(tmp_path):
    _claude_stub(tmp_path)
    _run(tmp_path, "cl new --mcps sonarqube")
    assert _adds(tmp_path) == ["sonarqube"]
    (tmp_path / "log").unlink()
    result = _run(tmp_path, "cl new --mcps -p hi")
    assert result.returncode == 0
    assert _adds(tmp_path) == ["sonarqube"]
    assert "claude -p hi" in _log(tmp_path)


def test_the_removed_with_flag_enables_nothing_and_reaches_claude_code(tmp_path):
    _claude_stub(tmp_path)
    _run(tmp_path, "cl new --with sonarqube")
    assert _adds(tmp_path) == []
    assert "claude --with sonarqube" in _log(tmp_path)


SAVED_WITH_HEADER = "# cl --mcps selection v2"


def _saved_with_file(tmp_path: Path, account: str = "main") -> Path:
    return tmp_path / "home" / ".local" / "state" / "dotfiles" / "claude-with" / account


def _saved_with(tmp_path: Path, account: str = "main") -> list[str]:
    header, *words = _saved_with_file(tmp_path, account).read_text().splitlines()
    assert header == SAVED_WITH_HEADER
    return words


def test_an_unknown_with_name_does_not_overwrite_the_saved_selection(tmp_path):
    _claude_stub(tmp_path)
    _run(tmp_path, "cl new --mcps sonarqube")
    result = _run(tmp_path, "cl new --mcps hello")
    assert result.returncode == 1
    assert _saved_with(tmp_path) == ["sonarqube"]


def test_only_known_with_names_are_saved(tmp_path):
    _claude_stub(tmp_path)
    _run(tmp_path, "cl new --mcps nope,sonarqube")
    assert _saved_with(tmp_path) == ["sonarqube"]


def _extension_entries(tmp_path: Path, *names: str) -> None:
    ext = tmp_path / "home" / ".config" / "zsh" / "claude-with.d"
    ext.mkdir(parents=True, exist_ok=True)
    lines = [f"restore_argv_{n.replace('-', '_')}=(claude mcp add {n})\nrevert_argv_{n.replace('-', '_')}=(claude mcp remove {n})\n" for n in names]
    (ext / "entries.zsh").write_text("".join(lines))


def test_an_mcps_pattern_enables_every_matching_entry_and_is_saved_as_typed(tmp_path):
    _claude_stub(tmp_path)
    _extension_entries(tmp_path, "jenkins-a", "jenkins-b", "other")
    result = _run(tmp_path, "cl new --mcps 'jenkins-*',sonarqube -p hi")
    assert result.returncode == 0, result.stderr
    assert sorted(_adds(tmp_path)) == ["jenkins-a", "jenkins-b", "sonarqube"]
    assert _saved_with(tmp_path) == ["jenkins-*", "sonarqube"]


def test_a_saved_pattern_holding_a_space_is_reused_whole_by_a_bare_mcps(tmp_path):
    _claude_stub(tmp_path)
    _run(tmp_path, "cl new --mcps '[sx ]onarqube' -p hi")
    assert _saved_with(tmp_path) == ["[sx ]onarqube"]
    (tmp_path / "log").unlink()
    result = _run(tmp_path, "cl new --mcps -p hi")
    assert result.returncode == 0, result.stderr
    assert _adds(tmp_path) == ["sonarqube"]


def test_a_bare_mcps_reads_a_selection_saved_in_the_older_space_separated_format(tmp_path):
    _claude_stub(tmp_path)
    _extension_entries(tmp_path, "alpha", "beta")
    legacy = _saved_with_file(tmp_path)
    legacy.parent.mkdir(parents=True)
    legacy.write_text("alpha beta\n")
    result = _run(tmp_path, "cl new --mcps -p hi")
    assert result.returncode == 0, result.stderr
    assert sorted(_adds(tmp_path)) == ["alpha", "beta"]


def test_a_bare_mcps_expands_a_saved_pattern_against_the_current_entries(tmp_path):
    _claude_stub(tmp_path)
    _extension_entries(tmp_path, "jenkins-a")
    _run(tmp_path, "cl new --mcps 'jenkins-*' -p hi")
    _extension_entries(tmp_path, "jenkins-a", "jenkins-b")
    (tmp_path / "log").unlink()
    result = _run(tmp_path, "cl new --mcps -p hi")
    assert result.returncode == 0, result.stderr
    assert sorted(_adds(tmp_path)) == ["jenkins-a", "jenkins-b"]


def test_an_mcps_pattern_that_matches_nothing_is_skipped_and_not_saved(tmp_path):
    _claude_stub(tmp_path)
    _run(tmp_path, "cl new --mcps sonarqube -p hi")
    (tmp_path / "log").unlink()
    result = _run(tmp_path, "cl new --mcps 'zz*',sonarqube -p hi")
    assert result.returncode == 0, result.stderr
    assert "no --mcps entry matches 'zz*'" in result.stderr
    assert _adds(tmp_path) == ["sonarqube"]
    assert _saved_with(tmp_path) == ["sonarqube"]


def test_a_malformed_mcps_pattern_is_skipped_and_not_saved(tmp_path):
    _claude_stub(tmp_path)
    result = _run(tmp_path, "cl new --mcps '[ab',sonarqube -p hi")
    assert result.returncode == 0, result.stderr
    assert "'[ab' is not a valid pattern" in result.stderr
    assert _adds(tmp_path) == ["sonarqube"]
    assert _saved_with(tmp_path) == ["sonarqube"]


def test_mcps_patterns_that_match_nothing_run_no_claude(tmp_path):
    _claude_stub(tmp_path)
    result = _run(tmp_path, "cl new --mcps 'zz*' -p hi")
    assert result.returncode == 1
    assert "no --mcps entry matches 'zz*'" in result.stderr
    assert _log(tmp_path) == []


def test_a_bare_with_fails_when_the_account_has_no_saved_selection(tmp_path):
    _claude_stub(tmp_path)
    _claude_home(tmp_path)
    _account_dir(tmp_path, "burst")
    _run(tmp_path, "cl new --mcps sonarqube")
    (tmp_path / "log").unlink()
    result = _run(tmp_path, "cl new --burst --mcps")
    assert (result.returncode, _log(tmp_path)) == (1, [])
    assert "no saved --mcps selection for account 'burst'" in result.stderr


def test_with_names_lists_builtin_and_extension_entries(tmp_path):
    ext = tmp_path / "home" / ".config" / "zsh" / "claude-with.d"
    ext.mkdir(parents=True)
    (ext / "private.zsh").write_text("local -a restore_argv_my_tool=(claude mcp add my-tool)\n")
    names = _run(tmp_path, "_claude_with_names").stdout.split()
    assert {"sonarqube", "coralogix", "idea", "my-tool"} <= set(names)
    assert "grafana" not in names
    assert len(names) == len(set(names))


def test_with_names_find_the_built_in_entries_when_the_function_file_is_a_stow_symlink(tmp_path):
    links = tmp_path / "stow links"
    links.mkdir()
    (links / "_claude_with").symlink_to(FUNCTIONS / "_claude_with")
    script = f"autoload +X _claude_with_names _claude_with_extension_ids\nfpath=({shlex.quote(str(links))})\n_claude_with_names"
    names = _run(tmp_path, script).stdout.split()
    assert {"sonarqube", "coralogix"} <= set(names)


def test_with_names_include_entries_an_extension_builds_dynamically(tmp_path):
    ext = tmp_path / "home" / ".config" / "zsh" / "claude-with.d"
    ext.mkdir(parents=True)
    (ext / "dynamic.zsh").write_text(
        'print -r -- "extension warning" >&2\n'
        "for _n in alpha beta-two; do\n"
        '  set -A "restore_argv_chip_${_n//-/_}" claude mcp add "chip-$_n"\n'
        "done\n"
    )
    result = _run(tmp_path, "_claude_with_names")
    assert {"chip-alpha", "chip-beta-two"} <= set(result.stdout.split())
    assert "extension warning" not in result.stderr


def test_cl_new_mcps_runs_every_claude_call_on_the_chosen_account(tmp_path):
    _env_stub(tmp_path)
    _claude_home(tmp_path)
    burst = _account_dir(tmp_path, "burst")
    result = _run(tmp_path, "cl new --burst --mcps sonarqube")
    assert result.returncode == 0
    cfgs = [line for line in _log(tmp_path) if line.startswith("cfg=")]
    assert len(cfgs) == 3
    assert all(line.startswith(f"cfg={burst} ") for line in cfgs)


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq not installed")
def test_secrets_hydrate_writes_private_key_verbatim_with_mode_600(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _stub(bin_dir, "bw", 'case "$1" in status) echo \'{"status":"unlocked"}\' ;; '
         'get) printf "%s\\n" \'{"sshKey":{"privateKey":"a\\\\tb"}}\' ;; esac')
    _stub(bin_dir, "ssh-keygen", "echo ssh-ed25519 PUB")
    _stub(bin_dir, "ssh-add", "true")
    result = _run(tmp_path, "secrets_hydrate", env={"BW_SESSION": "token"})
    key = tmp_path / "home" / ".ssh" / "id_ed25519"
    assert result.returncode == 0
    assert key.read_text() == "a\\tb\n"
    assert stat.S_IMODE(key.stat().st_mode) == 0o600


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq not installed")
def test_secrets_hydrate_leaves_existing_key_untouched(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _stub(bin_dir, "bw", 'echo \'{"status":"unlocked"}\'')
    key = tmp_path / "home" / ".ssh" / "id_ed25519"
    key.parent.mkdir(parents=True)
    key.write_text("existing")
    result = _run(tmp_path, "secrets_hydrate", env={"BW_SESSION": "token"})
    assert result.returncode == 0
    assert key.read_text() == "existing"


@pytest.mark.skipif(shutil.which("jq") is None, reason="jq not installed")
def test_secrets_hydrate_fails_when_item_has_no_key(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _stub(bin_dir, "bw", 'case "$1" in status) echo \'{"status":"unlocked"}\' ;; get) echo \'{}\' ;; esac')
    result = _run(tmp_path, "secrets_hydrate", env={"BW_SESSION": "token"})
    assert result.returncode == 1
    assert not (tmp_path / "home" / ".ssh" / "id_ed25519").exists()


def _secrets_block() -> str:
    text = (REPO_BIN.parent / "zsh" / ".zshrc").read_text()
    return text.split("# --- SECRET ENV VARS ---")[1].split("# --- END SECRET ENV VARS ---")[0]


def _load_secrets(tmp_path: Path, mode: int) -> subprocess.CompletedProcess:
    secrets = tmp_path / "home" / ".config" / "dotfiles" / "secrets.env"
    secrets.parent.mkdir(parents=True)
    secrets.write_text("RULE028_TOKEN=abc\n")
    secrets.chmod(mode)
    script = _secrets_block() + '\nprint -r -- "[${RULE028_TOKEN-}]"\n'
    return subprocess.run(
        ["zsh", "-f", "-c", script], capture_output=True, text=True, timeout=30, check=False,
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path / "home")},
    )


@pytest.mark.parametrize("mode", [0o600, 0o400])
def test_rule028_zsh_sources_a_private_secrets_file(tmp_path, mode):
    result = _load_secrets(tmp_path, mode)
    assert result.stdout.strip() == "[abc]"
    assert result.stderr == ""


@pytest.mark.parametrize("mode", [0o640, 0o604])
def test_rule028_zsh_skips_a_secrets_file_others_can_access(tmp_path, mode):
    result = _load_secrets(tmp_path, mode)
    assert result.stdout.strip() == "[]"
    assert "secrets.env skipped: group/other can access it" in result.stderr


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")
def test_claude_tmux_leaves_the_plugin_suffix_out_of_the_session_name(tmp_path):
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    script = "_claude_tmux team-plugins-3470654313 sh -c 'tmux display-message -p \"NAME=#S=\"'"
    returncode, output = _claude_tmux_on_pty(tmp_path, script, _tmux_env(tmp_path), cwd=work_dir)
    assert returncode == 0
    assert "NAME=work-team=" in _after_restore(output)
