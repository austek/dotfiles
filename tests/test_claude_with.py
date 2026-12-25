import os
import pty
import shutil
import subprocess
from pathlib import Path

import pytest

FUNCTIONS = (
    Path(__file__).resolve().parent.parent / "zsh" / ".config" / "zsh" / "functions"
)

pytestmark = pytest.mark.skipif(shutil.which("zsh") is None, reason="zsh not installed")

RECORDER = '#!/bin/sh\nprintf claude >> "$LOG"\nfor a in "$@"; do printf "\\037%s" "$a" >> "$LOG"; done\nprintf "\\n" >> "$LOG"\n'

EXTENSION = (
    "restore_argv_tricky=(claude mcp add tricky -H 'X-Note: a b; touch PWNED' -e 'TOKEN=${TRICKY_TOKEN}' -s local)\n"
    "revert_argv_tricky=(claude mcp remove tricky -s local)\n"
    "claude_with_secrets_tricky=(TRICKY_TOKEN)\n"
    "restore_argv_dash_name=(claude mcp add dash)\n"
    "revert_argv_dash_name=(claude mcp remove dash)\n"
)


def _setup(tmp_path: Path, extension: str = "") -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in ("claude", "tmux"):
        stub = bin_dir / name
        stub.write_text(RECORDER.replace("claude", name, 1))
        stub.chmod(0o755)
    home = tmp_path / "home"
    (home / ".config" / "zsh" / "claude-with.d").mkdir(parents=True)
    (home / ".config" / "zsh" / "claude-with.d" / "ext.zsh").write_text(extension)
    return {
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "HOME": str(home),
        "LOG": str(tmp_path / "log"),
    }


def _run(
    tmp_path: Path, script: str, env: dict[str, str]
) -> subprocess.CompletedProcess:
    setup = f"fpath=({FUNCTIONS} $fpath); autoload -Uz _claude_with _claude_tmux\n"
    return subprocess.run(
        ["zsh", "-f", "-c", setup + script],
        capture_output=True,
        text=True,
        env=env,
        cwd=tmp_path,
        timeout=30,
        check=False,
    )


def _calls(tmp_path: Path) -> list[list[str]]:
    log = tmp_path / "log"
    return (
        [line.split("\x1f") for line in log.read_text().splitlines()]
        if log.exists()
        else []
    )


def test_argv_boundaries_are_exact_and_placeholders_stay_literal(tmp_path):
    env = _setup(tmp_path, EXTENSION) | {"TRICKY_TOKEN": "s3cret"}
    result = _run(tmp_path, "_claude_with tricky -- --resume 'a b'", env)
    assert result.returncode == 0, result.stderr
    calls = _calls(tmp_path)
    assert calls[0] == [
        "claude",
        "mcp",
        "add",
        "tricky",
        "-H",
        "X-Note: a b; touch PWNED",
        "-e",
        "TOKEN=${TRICKY_TOKEN}",
        "-s",
        "local",
    ]
    assert calls[1] == ["claude", "--resume", "a b"]
    assert calls[2] == ["claude", "mcp", "remove", "tricky", "-s", "local"]
    assert not (tmp_path / "PWNED").exists()


def test_only_the_first_separator_is_consumed(tmp_path):
    env = _setup(tmp_path, EXTENSION) | {"TRICKY_TOKEN": "s3cret"}
    result = _run(tmp_path, "_claude_with tricky -- -- --burst", env)
    assert result.returncode == 0, result.stderr
    assert _calls(tmp_path)[1] == ["claude", "--", "--burst"]


def test_builtin_coralogix_placeholder_is_passed_unexpanded(tmp_path):
    env = _setup(tmp_path) | {"CORALOGIX_API_KEY": "s3cret"}
    result = _run(tmp_path, "_claude_with coralogix", env)
    assert result.returncode == 0, result.stderr
    assert "Authorization: Bearer ${CORALOGIX_API_KEY}" in _calls(tmp_path)[0]


def test_builtin_idea_adds_the_ide_server_for_one_session(tmp_path):
    result = _run(tmp_path, "_claude_with idea", _setup(tmp_path))
    assert result.returncode == 0, result.stderr
    calls = _calls(tmp_path)
    url = "http://127.0.0.1:64342/stream"
    add = ["claude", "mcp", "add", "--transport", "http", "idea", url, "-s", "local"]
    assert calls[0] == add
    assert calls[-1] == ["claude", "mcp", "remove", "idea", "-s", "local"]


def test_builtin_vmware_runs_the_server_installed_under_home(tmp_path):
    env = _setup(tmp_path)
    result = _run(tmp_path, "_claude_with vmware", env)
    assert result.returncode == 0, result.stderr
    calls = _calls(tmp_path)
    root = f"{env['HOME']}/.local/share/vmware-mcp"
    server = [f"{root}/venv/bin/python3", f"{root}/vmware_mcp.py"]
    assert calls[0] == ["claude", "mcp", "add", "vmware", "-s", "local", "--", *server]
    assert calls[-1] == ["claude", "mcp", "remove", "vmware", "-s", "local"]


def test_builtin_gdrive_keeps_the_client_secret_off_the_command_line(tmp_path):
    env = _setup(tmp_path) | {
        "GOOGLE_MCP_CLIENT_ID": "client-1",
        "GOOGLE_MCP_CLIENT_SECRET": "s3cret",
    }
    stub = tmp_path / "bin" / "claude"
    stub.write_text(
        RECORDER + 'printf "%s\\n" "${MCP_CLIENT_SECRET-}" >> "$LOG.env"\n'
    )
    result = _run(tmp_path, "_claude_with gdrive", env)
    assert result.returncode == 0, result.stderr
    add_env, session_env = (tmp_path / "log.env").read_text().splitlines()[:2]
    assert add_env == "s3cret"
    assert session_env == ""
    add = _calls(tmp_path)[0]
    assert add[1:5] == ["mcp", "add", "--transport", "http"]
    assert add[add.index("--client-id") + 1] == "client-1"
    assert add[add.index("--client-secret") + 1] == "--callback-port"
    assert not any("s3cret" in arg for arg in add)
    assert _calls(tmp_path)[-1] == ["claude", "mcp", "remove", "gdrive", "-s", "local"]


@pytest.mark.parametrize("missing", ["GOOGLE_MCP_CLIENT_ID", "GOOGLE_MCP_CLIENT_SECRET"])
def test_builtin_gdrive_needs_the_client_id_and_secret(tmp_path, missing):
    present = {"GOOGLE_MCP_CLIENT_ID": "client-1", "GOOGLE_MCP_CLIENT_SECRET": "s3cret"}
    present.pop(missing)
    result = _run(tmp_path, "_claude_with gdrive", _setup(tmp_path) | present)
    assert result.returncode == 1
    assert f"${missing} is not set" in result.stderr
    assert _calls(tmp_path) == []


def test_missing_placeholder_secret_skips_the_entry(tmp_path):
    env = _setup(tmp_path, EXTENSION)
    result = _run(tmp_path, "_claude_with tricky", env)
    assert result.returncode == 1
    assert "$TRICKY_TOKEN is not set" in result.stderr
    assert _calls(tmp_path) == []


def test_hyphenated_name_maps_to_underscored_array(tmp_path):
    env = _setup(tmp_path, EXTENSION)
    result = _run(tmp_path, "_claude_with dash-name", env)
    assert result.returncode == 0, result.stderr
    assert _calls(tmp_path)[0] == ["claude", "mcp", "add", "dash"]


@pytest.mark.parametrize(
    "name", ["idea[$(touch PWNED)]", "tricky[@]", "idea[1]", "a b", "x;y"]
)
def test_names_outside_the_safe_set_are_rejected_without_evaluation(tmp_path, name):
    env = _setup(tmp_path, EXTENSION)
    result = _run(tmp_path, f"_claude_with {_zsh_quote(name)}", env)
    assert f"invalid name '{name}' (allowed: letters, digits, _ and -)" in result.stderr
    assert not (tmp_path / "PWNED").exists()
    assert _calls(tmp_path) == []


def _zsh_quote(text: str) -> str:
    return "'" + text.replace("'", "'\\''") + "'"


def test_revert_runs_on_sigterm_and_exit_status_is_143(tmp_path):
    env = _setup(tmp_path)
    (tmp_path / "bin" / "claude").write_text(
        RECORDER + 'case "$1" in mcp) ;; *) kill -TERM $PPID; sleep 0.3 ;; esac\n'
    )
    result = _run(tmp_path, "_claude_with sonarqube", env)
    assert result.returncode == 143
    assert ["claude", "mcp", "remove", "sonarqube", "-s", "local"] in _calls(tmp_path)


def test_claude_exit_status_is_propagated_after_revert(tmp_path):
    env = _setup(tmp_path)
    (tmp_path / "bin" / "claude").write_text(
        RECORDER + 'case "$1" in mcp) ;; *) exit 7 ;; esac\n'
    )
    result = _run(tmp_path, "_claude_with sonarqube", env)
    assert result.returncode == 7
    assert _calls(tmp_path)[-1] == ["claude", "mcp", "remove", "sonarqube", "-s", "local"]


def test_already_enabled_is_left_alone_and_not_reverted(tmp_path):
    env = _setup(tmp_path)
    (tmp_path / "bin" / "claude").write_text(
        RECORDER + 'case "$1" in mcp) echo "already exists" >&2; exit 1 ;; esac\n'
    )
    result = _run(tmp_path, "_claude_with sonarqube", env)
    assert "sonarqube already enabled" in result.stdout
    assert not any(call[1:3] == ["mcp", "remove"] for call in _calls(tmp_path))


ALREADY = RECORDER + 'case "$2" in add) echo "already exists" >&2; exit 1 ;; esac\n'


def _hold_dir(env: dict[str, str], tmp_path: Path, name: str) -> Path:
    key = _cksum(f"{env['HOME']}/.claude\0{tmp_path.resolve()}\0{name}")
    return Path(env["HOME"]) / ".local/state/dotfiles/claude-with-holds" / key


def _dead_pid() -> int:
    proc = subprocess.Popen(["true"])
    proc.wait()
    return proc.pid


def _held_by(env: dict[str, str], tmp_path: Path, holder: int) -> Path:
    hold = _hold_dir(env, tmp_path, "sonarqube")
    hold.mkdir(parents=True)
    (hold / "added").touch()
    (hold / str(holder)).touch()
    return hold


def test_an_entry_this_session_added_is_reverted_and_its_hold_removed(tmp_path):
    env = _setup(tmp_path)
    _run(tmp_path, "_claude_with sonarqube", env)
    assert _calls(tmp_path)[-1] == ["claude", "mcp", "remove", "sonarqube", "-s", "local"]
    assert not _hold_dir(env, tmp_path, "sonarqube").exists()


def test_an_entry_another_live_cl_session_holds_is_shared_and_kept(tmp_path):
    env = _setup(tmp_path)
    (tmp_path / "bin" / "claude").write_text(ALREADY)
    hold = _held_by(env, tmp_path, os.getpid())
    result = _run(tmp_path, "_claude_with sonarqube", env)
    assert "sonarqube already enabled by another cl session" in result.stdout
    assert not any(call[1:3] == ["mcp", "remove"] for call in _calls(tmp_path))
    assert {p.name for p in hold.iterdir()} == {"added", str(os.getpid())}


def test_a_session_started_through_a_symlink_shares_the_projects_hold(tmp_path):
    env = _setup(tmp_path)
    (tmp_path / "bin" / "claude").write_text(ALREADY)
    _held_by(env, tmp_path, os.getpid())
    (tmp_path / "link").symlink_to(tmp_path.resolve())
    result = _run(tmp_path, "cd link && _claude_with sonarqube", env)
    assert "sonarqube already enabled by another cl session" in result.stdout


def test_the_last_live_holder_reverts_and_prunes_dead_holders(tmp_path):
    env = _setup(tmp_path)
    (tmp_path / "bin" / "claude").write_text(ALREADY)
    hold = _held_by(env, tmp_path, _dead_pid())
    result = _run(tmp_path, "_claude_with sonarqube", env)
    assert "sonarqube already enabled by another cl session" in result.stdout
    assert _calls(tmp_path)[-1] == ["claude", "mcp", "remove", "sonarqube", "-s", "local"]
    assert not hold.exists()


def test_an_added_entry_that_cannot_be_recorded_is_reverted_and_skipped(tmp_path):
    env = _setup(tmp_path)
    hold = _hold_dir(env, tmp_path, "sonarqube")
    hold.parent.mkdir(parents=True)
    hold.write_text("")
    result = _run(tmp_path, "_claude_with sonarqube", env)
    assert "could not record sonarqube" in result.stderr
    assert _calls(tmp_path)[-1] == ["claude", "mcp", "remove", "sonarqube", "-s", "local"]
    assert result.returncode == 1


def test_a_subshell_session_records_its_own_pid_not_its_parents(tmp_path):
    env = _setup(tmp_path)
    hold = _hold_dir(env, tmp_path, "sonarqube")
    (tmp_path / "bin" / "claude").write_text(
        RECORDER + f'case "$1" in mcp) ;; *) ls {hold} > {tmp_path / "holders"} ;; esac\n'
    )
    _run(tmp_path, f"print -n $$ > {tmp_path / 'outer'}; ( _claude_with sonarqube ); :", env)
    holders = set((tmp_path / "holders").read_text().split()) - {"added"}
    assert len(holders) == 1
    assert holders != {(tmp_path / "outer").read_text()}


def test_an_entry_added_outside_cl_is_never_shared_or_reverted(tmp_path):
    env = _setup(tmp_path)
    (tmp_path / "bin" / "claude").write_text(ALREADY)
    result = _run(tmp_path, "_claude_with sonarqube", env)
    assert "sonarqube already enabled in local scope, leaving as-is" in result.stdout
    assert not any(call[1:3] == ["mcp", "remove"] for call in _calls(tmp_path))
    assert not _hold_dir(env, tmp_path, "sonarqube").exists()


def test_unknown_valid_name_keeps_the_no_restore_entry_message(tmp_path):
    result = _run(tmp_path, "_claude_with nope", _setup(tmp_path))
    assert "no restore entry for 'nope'" in result.stderr
    assert result.returncode == 1


HINT_EXTENSION = """_claude_with_hint() {
  case $1 in
    tool-*) print -r -- "claude --mcps: create it with: tool-env create ${1#tool-}" >&2 ;;
  esac
}
"""


def test_extension_hint_is_printed_for_a_missing_entry_it_recognises(tmp_path):
    result = _run(tmp_path, "_claude_with tool-foo", _setup(tmp_path, HINT_EXTENSION))
    assert "no restore entry for 'tool-foo'" in result.stderr
    assert "create it with: tool-env create foo" in result.stderr
    assert result.returncode == 1


def test_extension_hint_stays_silent_for_other_names(tmp_path):
    result = _run(tmp_path, "_claude_with nope", _setup(tmp_path, HINT_EXTENSION))
    assert "create it with" not in result.stderr


def test_entry_without_revert_is_skipped_and_reported(tmp_path):
    ext = "restore_argv_norev=(claude mcp add norev)\n"
    result = _run(tmp_path, "_claude_with norev sonarqube", _setup(tmp_path, ext))
    assert "no revert entry for 'norev'" in result.stderr
    assert "cl new --mcps: running WITHOUT: norev" in result.stderr
    assert not any(call[1:4] == ["mcp", "add", "norev"] for call in _calls(tmp_path))
    assert any(call[1:4] == ["mcp", "add", "sonarqube"] for call in _calls(tmp_path))


def test_partial_skip_warns_before_launching_claude(tmp_path):
    env = _setup(tmp_path, EXTENSION)
    result = _run(tmp_path, "_claude_with sonarqube tricky nope -- go", env)
    assert result.returncode == 0
    assert "cl new --mcps: running WITHOUT: tricky nope" in result.stderr
    assert _calls(tmp_path)[1] == ["claude", "go"]


def test_failed_add_counts_as_skipped(tmp_path):
    env = _setup(tmp_path)
    (tmp_path / "bin" / "claude").write_text(
        RECORDER + 'case "$1" in mcp) echo boom >&2; exit 1 ;; esac\n'
    )
    result = _run(tmp_path, "_claude_with sonarqube", env)
    assert "failed to add sonarqube" in result.stderr
    assert "nothing enabled, aborting" in result.stderr
    assert result.returncode == 1


def test_all_skipped_does_not_print_running_without(tmp_path):
    result = _run(tmp_path, "_claude_with nope", _setup(tmp_path))
    assert "running WITHOUT" not in result.stderr


def test_failed_revert_tells_the_user_how_to_clean_up(tmp_path):
    env = _setup(tmp_path)
    (tmp_path / "bin" / "claude").write_text(
        RECORDER + 'case "$2" in remove) exit 1 ;; esac\n'
    )
    result = _run(tmp_path, "_claude_with sonarqube", env)
    assert (
        "cl new --mcps: failed to revert sonarqube; run: claude mcp remove sonarqube -s local"
        in result.stderr
    )


def test_failed_revert_hint_shows_the_entrys_own_revert_command(tmp_path):
    extension = (
        "restore_argv_plug=(claude mcp add plug)\n"
        "revert_argv_plug=(claude plugin disable 'my plug')\n"
    )
    env = _setup(tmp_path, extension)
    (tmp_path / "bin" / "claude").write_text(
        RECORDER + 'case "$2" in disable) exit 1 ;; esac\n'
    )
    result = _run(tmp_path, "_claude_with plug", env)
    assert (
        "failed to revert plug; run: claude plugin disable my\\ plug" in result.stderr
    )


def test_old_restore_commands_format_is_flagged(tmp_path):
    ext = 'restore_commands[old]="claude mcp add old"\nrevert_commands[old]="claude mcp remove old"\n'
    result = _run(tmp_path, "_claude_with sonarqube", _setup(tmp_path, ext))
    assert "uses the removed restore_commands format" in result.stderr
    assert (
        "restore_argv_<id>/revert_argv_<id>/claude_with_secrets_<id>" in result.stderr
    )


def test_invalid_declared_secret_name_skips_the_entry(tmp_path):
    ext = "restore_argv_bad=(claude mcp add bad)\nrevert_argv_bad=(claude mcp remove bad)\nclaude_with_secrets_bad=('X;y')\n"
    result = _run(tmp_path, "_claude_with bad sonarqube", _setup(tmp_path, ext))
    assert "invalid secret name 'X;y'" in result.stderr
    assert "running WITHOUT: bad" in result.stderr
    assert not any(call[1:4] == ["mcp", "add", "bad"] for call in _calls(tmp_path))


def _pty_run(tmp_path: Path, script: str, env: dict[str, str]) -> None:
    master, slave = pty.openpty()
    setup = f"fpath=({FUNCTIONS} $fpath); autoload -Uz _claude_with _claude_tmux\n_claude_tmux() {{ command _claude_tmux \"$@\"; }}\n"
    try:
        subprocess.run(
            ["zsh", "-f", "-c", setup + script],
            stdin=slave,
            stdout=slave,
            stderr=slave,
            env=env,
            cwd=tmp_path,
            timeout=30,
            check=False,
        )
    finally:
        os.close(master)
        os.close(slave)


def _tmux_stub(tmp_path: Path) -> dict[str, str]:
    env = _setup(tmp_path)
    stub = tmp_path / "bin" / "_claude_tmux"
    stub.write_text(RECORDER.replace("claude", "_claude_tmux", 1))
    stub.chmod(0o755)
    return env


def _cksum(text: str) -> str:
    return (
        subprocess.run(["cksum"], input=text.encode(), capture_output=True, check=True)
        .stdout.split()[0]
        .decode()
    )


def test_tmux_session_name_starts_with_the_account(tmp_path):
    env = _tmux_stub(tmp_path) | {"DOTFILES_CLAUDE_ACCOUNT": "burst"}
    _pty_run(tmp_path, "_claude_with sonarqube", env)
    assert _calls(tmp_path)[0][1].startswith("burst-with-sonarqube-")


def test_tmux_reexec_forwards_session_name_and_arguments_intact(tmp_path):
    env = _tmux_stub(tmp_path)
    _pty_run(tmp_path, "_claude_with sonarqube coralogix -- --resume 'a b'", env)
    call = _calls(tmp_path)[0]
    session = f"main-with-coralogix-sonarqube-{_cksum('sonarqube coralogix -- --resume a b')}"
    assert call == [
        "_claude_tmux",
        session,
        "zsh",
        "-ic",
        'if [[ -n ${DOTFILES_CLAUDE_API_KEY-} ]]; then export ANTHROPIC_API_KEY=$DOTFILES_CLAUDE_API_KEY; elif [[ ${DOTFILES_CLAUDE_ACCOUNT:-main} != main ]]; then unset ANTHROPIC_API_KEY; fi; _claude_with "$@"',
        "_claude_with",
        "sonarqube",
        "coralogix",
        "--",
        "--resume",
        "a b",
    ]


def test_tmux_session_name_is_stable_across_runs(tmp_path):
    env = _tmux_stub(tmp_path)
    _pty_run(tmp_path, "_claude_with sonarqube; _claude_with sonarqube", env)
    calls = _calls(tmp_path)
    assert len(calls) == 2
    assert calls[0][1] == calls[1][1]


def test_tmux_session_selection_stops_at_double_dash(tmp_path):
    env = _tmux_stub(tmp_path)
    _pty_run(tmp_path, "_claude_with sonarqube -- zzz aaa", env)
    assert _calls(tmp_path)[0][1].startswith("main-with-sonarqube-")


@pytest.mark.parametrize("flag", ["--print", "-p"])
def test_print_flag_bypasses_the_tmux_reexec(tmp_path, flag):
    env = _tmux_stub(tmp_path)
    _pty_run(tmp_path, f"_claude_with sonarqube -- {flag} hi", env)
    calls = _calls(tmp_path)
    assert all(call[0] != "_claude_tmux" for call in calls)
    assert ["claude", flag, "hi"] in calls


def test_tmux_env_bypasses_the_reexec(tmp_path):
    env = _tmux_stub(tmp_path) | {"TMUX": "/tmp/x,1,0"}
    _pty_run(tmp_path, "_claude_with sonarqube", env)
    calls = _calls(tmp_path)
    assert all(call[0] != "_claude_tmux" for call in calls)
    assert ["claude"] in calls
