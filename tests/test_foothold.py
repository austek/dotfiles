import os
import shutil
import subprocess
from pathlib import Path

import pytest
from dotfiles_setup import foothold
from dotfiles_setup.log import Logger

PATH_ENTRIES = ("~/.local/bin", "~/.dotfiles/bin", "/usr/bin")


@pytest.fixture(autouse=True)
def tools_present(monkeypatch):
    monkeypatch.setattr("dotfiles_setup.foothold.shutil.which", lambda tool: f"/usr/bin/{tool}")


@pytest.fixture(autouse=True)
def outside_tmux(monkeypatch):
    monkeypatch.delenv("TMUX", raising=False)
    monkeypatch.delenv("TMUX_PANE", raising=False)
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)


def _recording_run(returncode=0, stderr="", fail_on=None):
    calls = []

    def run(argv, **_):
        calls.append(tuple(argv))
        code = returncode if fail_on in (None, argv[0]) else 0
        return subprocess.CompletedProcess(argv, code, stdout=_stdout(argv), stderr=stderr)

    return run, calls


def _install(tmp_path, account="main", dry_run=False, run=None, burst_dir=None):
    run = run or _recording_run()[0]
    return foothold.install_foothold(
        Logger(dry_run=dry_run), account, unit_dir=tmp_path, run=run, burst_dir=burst_dir or tmp_path / "no-burst",
        path_entries=PATH_ENTRIES,
    )


def _logged_in_burst(tmp_path):
    burst = tmp_path / "burst"
    burst.mkdir(exist_ok=True)
    (burst / ".credentials.json").write_text("{}")
    return burst


def test_main_names_are_plain_foothold_and_the_hostname():
    assert foothold.session_name("main") == "claude-foothold"
    assert foothold.unit_name("main") == "claude-foothold.service"
    assert foothold.remote_control_name("main") == "%H"


def test_burst_names_append_burst():
    assert foothold.session_name("burst") == "claude-foothold-burst"
    assert foothold.unit_name("burst") == "claude-foothold-burst.service"
    assert foothold.remote_control_name("burst") == "%H-burst"


def test_rendered_main_unit_names_the_remote_control_session_after_the_hostname():
    unit = foothold.render_unit("main", PATH_ENTRIES)
    assert _exec_start(unit).endswith("claude-foothold-launch --start claude-foothold %h/Workspace %H")
    assert "--settings" not in unit


def test_rendered_burst_unit_runs_the_burst_account_as_hostname_burst():
    unit = foothold.render_unit("burst", PATH_ENTRIES)
    assert _exec_start(unit).endswith("--start claude-foothold-burst %h/Workspace %H-burst burst")
    assert ("ExecStopPost=-/usr/bin/env tmux -S %t/claude-foothold/claude-foothold-burst "
            "kill-session -t =claude-foothold-burst\n") in unit


def _exec_start(unit):
    return next(line for line in unit.splitlines() if line.startswith("ExecStart="))


@pytest.mark.parametrize("account", foothold.ACCOUNTS)
def test_sec012_rendered_unit_has_no_shell_string(account):
    unit = foothold.render_unit(account, PATH_ENTRIES)
    line = _exec_start(unit)
    assert "sh -c" not in unit
    assert "/bin/sh" not in unit
    assert "bash" not in line
    assert not any(token in line for token in (";", "|", "&&", "`", "$("))
    command = line.removeprefix("ExecStart=")
    assert command.startswith("%h/.dotfiles/bin/claude-foothold-launch --start ")


def test_rendered_unit_path_is_the_list_with_percent_h():
    unit = foothold.render_unit("main", ("~/.local/bin", "~/.krew/bin", "/usr/bin"))
    assert 'Environment="PATH=%h/.local/bin:%h/.krew/bin:/usr/bin"' in unit


def test_rendered_unit_path_keeps_a_literal_percent_literal_and_the_home_prefix_expandable():
    unit = foothold.render_unit("main", ("/opt/%h/bin", "~/.local/bin"))
    assert 'Environment="PATH=/opt/%%h/bin:%h/.local/bin"' in unit


def test_rendered_unit_path_changes_with_the_list():
    assert foothold.render_unit("main", ("~/a",)) != foothold.render_unit("main", ("~/b",))


def test_rendered_unit_waits_for_connectivity_before_launching():
    unit = foothold.render_unit("main", PATH_ENTRIES)
    assert unit.index("ExecStartPre=") < unit.index("ExecStart=")
    assert foothold.NETWORK_PROBE_URL in unit
    assert "TimeoutStartSec=300" in unit


def test_rendered_unit_starts_the_session_in_the_workspace_directory():
    assert " %h/Workspace " in _exec_start(foothold.render_unit("main", PATH_ENTRIES))


def test_rendered_unit_resolves_curl_through_path():
    assert "ExecStartPre=/usr/bin/env curl " in foothold.render_unit("main", PATH_ENTRIES)


@pytest.mark.parametrize("account", foothold.ACCOUNTS)
def test_rendered_unit_is_started_once_the_launcher_reports_its_session_and_active_while_it_runs(account):
    service = foothold.render_unit(account, PATH_ENTRIES).splitlines()
    assert "Type=notify" in service
    assert "NotifyAccess=all" in service
    assert not any(line.startswith(("RemainAfterExit=", "Type=oneshot")) for line in service)


def test_rendered_unit_retries_after_a_failed_connectivity_probe():
    unit = foothold.render_unit("main", PATH_ENTRIES)
    assert "Restart=on-failure" in unit
    assert "RestartSec=30" in unit


def test_rendered_unit_finds_the_sonarqube_cli_through_the_user_bin_dir_link():
    unit = foothold.render_unit("main", PATH_ENTRIES)
    assert "%h/.local/bin" in unit
    assert "sonarqube-cli" not in unit


@pytest.mark.parametrize("account", foothold.ACCOUNTS)
def test_rendered_unit_reads_no_secrets_file(account):
    unit = foothold.render_unit(account, PATH_ENTRIES)
    assert "EnvironmentFile" not in unit
    assert "secrets.env" not in unit


def test_rendered_unit_launches_claude_through_the_launcher():
    unit = foothold.render_unit("main", PATH_ENTRIES)
    assert "%h/.dotfiles/bin/claude-foothold-launch" in unit
    assert "claude --remote-control" not in unit


def _installed_unit(tmp_path, account="main", content=None):
    unit = tmp_path / foothold.unit_name(account)
    unit.write_text(foothold.render_unit(account, PATH_ENTRIES) if content is None else content)
    return unit


def _restart(tmp_path, account="main", dry_run=False, run=None):
    run = run or _recording_run()[0]
    return foothold.restart_foothold(
        Logger(dry_run=dry_run), account, unit_dir=tmp_path, run=run, path_entries=PATH_ENTRIES,
    )


PROBE = ("curl", "-s", "--max-time", "5", "-o", "/dev/null", foothold.NETWORK_PROBE_URL)
OUTSIDE_SESSIONS = ("systemd-run", "--user", "--wait", "--collect", "--quiet", "--")
SOCKET = {
    account: f"/run/user/{os.getuid()}/claude-foothold/{foothold.session_name(account)}" for account in foothold.ACCOUNTS
}
HAS_SESSION = {
    account: ("tmux", "-S", SOCKET[account], "has-session", "-t", f"={foothold.session_name(account)}")
    for account in foothold.ACCOUNTS
}
BOUNDED_OUTSIDE_SESSIONS = (*OUTSIDE_SESSIONS[:-1], "--property=RuntimeMaxSec=5", "--")
OLD_SESSION_END = {
    account: (*BOUNDED_OUTSIDE_SESSIONS, "tmux", "-L", "default", "kill-session", "-t",
              f"={foothold.session_name(account)}")
    for account in foothold.ACCOUNTS
}
OLD_SESSION_CHECK = {
    account: (*BOUNDED_OUTSIDE_SESSIONS[:-1], "--pipe", "--", "tmux", "-L", "default", "has-session", "-t",
              f"={foothold.session_name(account)}")
    for account in foothold.ACCOUNTS
}
INVOCATION = {
    account: ("systemctl", "--user", "show", "-p", "ActiveState", "-p", "InvocationID", foothold.unit_name(account))
    for account in foothold.ACCOUNTS
}


def _stdout(argv):
    return "ActiveState=active\nInvocationID=aaa\n" if tuple(argv) in INVOCATION.values() else ""
MISSING_SESSION_CHECKS = {account: [HAS_SESSION[account]] * 3 for account in foothold.ACCOUNTS}
ENABLE = {account: ("systemctl", "--user", "enable", foothold.unit_name(account)) for account in foothold.ACCOUNTS}
RELOAD = ("systemctl", "--user", "daemon-reload")
RESTART = ("systemd-run", "--user", "--wait", "--collect", "--quiet", "--", "systemctl", "--user", "restart", "claude-foothold.service")


def test_restart_probes_the_network_then_reloads_restarts_and_ends_the_old_session(tmp_path):
    _installed_unit(tmp_path)
    run, calls = _recording_run()
    assert _restart(tmp_path, run=run) is True
    assert calls == [PROBE, RELOAD, RESTART, HAS_SESSION["main"], OLD_SESSION_END["main"]]


def test_rendered_unit_ends_the_session_after_every_stop_including_one_before_readiness_never_on_start():
    unit = foothold.render_unit("main", PATH_ENTRIES)
    assert "ExecStopPost=-/usr/bin/env tmux -S %t/claude-foothold/claude-foothold kill-session -t =claude-foothold\n" in unit
    assert "\nExecStop=" not in unit
    assert "ExecStartPre=-" not in unit
    assert "--start claude-foothold " in unit


def test_restart_rewrites_a_stale_unit_and_reloads_before_restarting(tmp_path):
    unit = _installed_unit(tmp_path, content="[Service]\nExecStart=old\n")
    run, calls = _recording_run()
    assert _restart(tmp_path, run=run) is True
    assert unit.read_text() == foothold.render_unit("main", PATH_ENTRIES)
    assert calls[:3] == [PROBE, RELOAD, RESTART]


@pytest.mark.parametrize("content", ["stale", None])
def test_restart_does_not_restart_when_the_reload_fails(tmp_path, content):
    _installed_unit(tmp_path, content=content)
    run, calls = _recording_run(returncode=1, fail_on="systemctl")
    assert _restart(tmp_path, run=run) is False
    assert calls == [PROBE, RELOAD]


def test_restart_leaves_the_unit_and_session_alone_when_the_network_is_down(tmp_path):
    unit = _installed_unit(tmp_path, content="stale")
    run, calls = _recording_run(returncode=1, fail_on="curl")
    assert _restart(tmp_path, run=run) is False
    assert calls == [PROBE]
    assert unit.read_text() == "stale"


def test_restart_warns_instead_of_raising_when_systemctl_cannot_launch(tmp_path, capsys):
    _installed_unit(tmp_path)

    def run(argv, **_):
        raise PermissionError("denied")

    assert _restart(tmp_path, run=run) is False
    assert "Could not restart" in capsys.readouterr().out


def test_restart_without_an_installed_unit_warns_and_runs_nothing(tmp_path, capsys):
    run, calls = _recording_run()
    assert _restart(tmp_path, run=run) is False
    assert calls == []
    assert "dfctl apply" in capsys.readouterr().out


def test_restart_dry_run_runs_nothing(tmp_path):
    _installed_unit(tmp_path)
    run, calls = _recording_run()
    assert _restart(tmp_path, dry_run=True, run=run) is True
    assert calls == []


def test_restart_reports_failure_when_systemctl_fails(tmp_path, capsys):
    _installed_unit(tmp_path)
    assert _restart(tmp_path, run=_recording_run(returncode=1, stderr="no bus", fail_on="systemctl")[0]) is False
    assert "no bus" in capsys.readouterr().out


def _jq_dir():
    found = shutil.which("jq")
    return str(Path(found).parent) if found else "/usr/bin"


def _run_launcher(tmp_path, claude_script, args, secrets=None, secrets_mode=0o600, preset=None):
    home = tmp_path / "home"
    (home / ".config/dotfiles").mkdir(parents=True)
    if preset is not None:
        (home / ".config/dotfiles/state.json").write_text(f'{{"preset_name": "{preset}"}}')
    if secrets is not None:
        secrets_file = home / ".config/dotfiles/secrets.env"
        secrets_file.write_text(secrets)
        secrets_file.chmod(secrets_mode)
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    claude = fake_bin / "claude"
    claude.write_text(f"#!/bin/sh\n{claude_script}\n")
    claude.chmod(0o755)
    launcher = Path(__file__).parent.parent / "bin" / "claude-foothold-launch"
    result = subprocess.run(
        [str(launcher), *args],
        env={"HOME": str(home), "PATH": f"{fake_bin}:{_jq_dir()}:/usr/bin:/bin"},
        capture_output=True, text=True, check=True, cwd=tmp_path,
    )
    return result.stdout.strip()


def test_launcher_exports_secrets_to_claude(tmp_path):
    out = _run_launcher(tmp_path, 'echo "$FOO|$1|$2|$3"', ["foothold-x"], secrets="FOO='bar baz'\n")
    assert out == "bar baz|--remote-control|foothold-x|"


SHOW_OTEL = 'echo "${CLAUDE_OTEL_ACCOUNT-unset}|$OTEL_RESOURCE_ATTRIBUTES"'


needs_jq = pytest.mark.skipif(shutil.which("jq") is None, reason="jq not installed")


@needs_jq
def test_launcher_labels_the_otel_account_main(tmp_path):
    out = _run_launcher(tmp_path, SHOW_OTEL, ["n"], preset="personal")
    account, attrs = out.splitlines()[-1].split("|")
    assert account == "unset"
    assert "account=main" in attrs.split(",")


@needs_jq
def test_launcher_labels_the_otel_account_burst(tmp_path):
    out = _run_launcher(tmp_path, SHOW_OTEL, ["n", "burst"], preset="personal")
    assert "account=burst" in out.splitlines()[-1].split("|")[1].split(",")


def test_rule029_launcher_ignores_group_readable_secrets(tmp_path):
    out = _run_launcher(tmp_path, 'echo "[$FOO]"', ["n"], secrets="FOO=leak\n", secrets_mode=0o644)
    assert out == "[]"


def _launch_with_secrets_node(tmp_path, prepare, fake_uid=None):
    home = tmp_path / "home"
    (home / ".config/dotfiles").mkdir(parents=True)
    prepare(home / ".config/dotfiles/secrets.env")
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    if fake_uid is not None:
        fake_id = fake_bin / "id"
        fake_id.write_text(f"#!/bin/sh\necho {fake_uid}\n")
        fake_id.chmod(0o755)
    claude = fake_bin / "claude"
    claude.write_text('#!/bin/sh\necho "[$FOO]"\n')
    claude.chmod(0o755)
    launcher = Path(__file__).parent.parent / "bin" / "claude-foothold-launch"
    return subprocess.run(
        [str(launcher), "n"], env={"HOME": str(home), "PATH": f"{fake_bin}:/usr/bin:/bin"},
        capture_output=True, text=True, check=True, cwd=tmp_path,
    )


def _file(mode):
    def prepare(path):
        path.write_text("FOO=leak\n")
        path.chmod(mode)
    return prepare


@pytest.mark.parametrize("mode", [0o640, 0o604, 0o644, 0o660, 0o606])
def test_rule029_launcher_skips_and_warns_for_any_group_or_other_access(tmp_path, mode):
    result = _launch_with_secrets_node(tmp_path, _file(mode))
    assert result.stdout.strip() == "[]"
    assert "secrets.env skipped: group/other can access it" in result.stderr


@pytest.mark.parametrize("mode", [0o600, 0o400])
def test_rule029_launcher_loads_owner_only_secrets_without_warning(tmp_path, mode):
    result = _launch_with_secrets_node(tmp_path, _file(mode))
    assert result.stdout.strip() == "[leak]"
    assert "skipped" not in result.stderr


def test_rule029_launcher_skips_a_symlink_to_a_group_readable_file(tmp_path):
    def prepare(path):
        target = tmp_path / "target.env"
        _file(0o640)(target)
        path.symlink_to(target)
    result = _launch_with_secrets_node(tmp_path, prepare)
    assert result.stdout.strip() == "[]"
    assert "skipped" in result.stderr


def test_rule029_launcher_skips_a_file_owned_by_another_user(tmp_path):
    result = _launch_with_secrets_node(tmp_path, _file(0o600), fake_uid=os.geteuid() + 1)
    assert result.stdout.strip() == "[]"
    assert f"secrets.env skipped: owned by uid {os.geteuid()}" in result.stderr


def test_rule029_launcher_skips_a_non_regular_file(tmp_path):
    def prepare(path):
        path.mkdir()
        path.chmod(0o700)
    result = _launch_with_secrets_node(tmp_path, prepare)
    assert result.stdout.strip() == "[]"
    assert "not a regular file" in result.stderr


def test_rule029_launcher_parses_secrets_as_data_not_shell(tmp_path):
    secrets = (
        "# comment\n\nPLAIN=abc def\nTICK=`touch pwned`$(touch pwned)\nDQ=\"x y\"\nSQ='p q'\n1BAD=no\n"
        "PADDED=  ' keep me '  \nTRAILING='abc' \nNO_NEWLINE=last"
    )
    out = _run_launcher(
        tmp_path, 'echo "$PLAIN|$TICK|$DQ|$SQ|$PADDED|$TRAILING|$NO_NEWLINE"', ["n"], secrets=secrets,
    )
    assert out == "abc def|`touch pwned`$(touch pwned)|x y|p q| keep me |abc|last"
    assert not (tmp_path / "pwned").exists()


def test_launcher_runs_claude_without_a_secrets_file(tmp_path):
    assert _run_launcher(tmp_path, "echo ok", ["n"]) == "ok"


def test_launcher_runs_the_burst_account_with_its_config_dir(tmp_path):
    out = _run_launcher(tmp_path, 'echo "$CLAUDE_CONFIG_DIR|$1|$2"', ["host-burst", "burst"])
    burst = tmp_path / "home" / ".claude-burst"
    assert out == f"{burst}|--remote-control|host-burst"
    assert burst.is_dir()


def _fake_tool(fake_bin, name, body):
    tool = fake_bin / name
    tool.write_text(f"#!/bin/sh\n{body}")
    tool.chmod(0o755)


def _launcher_beside_a_failing_secrets_check(tmp_path):
    launcher_dir = tmp_path / "launcher"
    launcher_dir.mkdir()
    launcher = launcher_dir / "claude-foothold-launch"
    shutil.copy2(Path(__file__).parent.parent / "bin" / "claude-foothold-launch", launcher)
    _fake_tool(launcher_dir, "claude-env-load", "exit 1\n")
    return launcher


def _run_start(
    tmp_path, args, session_checks, new_session_rc=0, with_tmux=True, secrets=None, secrets_mode=0o600,
    launcher=None,
):
    """`session_checks` lists has-session's answers in call order (True: the session exists); later calls answer no."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    answers = tmp_path / "has-session-answers"
    codes = {True: "0\n", False: "1\n", "timeout": "124\n"}
    answers.write_text("".join(codes[answer] for answer in session_checks))
    if with_tmux:
        _fake_tool(
            fake_bin, "tmux",
            'for a in "$@"; do printf "%s\\n" "$a"; done >> "$TMUX_LOG"; printf -- "--\\n" >> "$TMUX_LOG"\n'
            '[ "$1" = -S ] || exit 0\n'
            'shift 2\n'
            'if [ "$1" = has-session ]; then\n'
            '    code=$(head -n 1 "$ANSWERS"); sed -i 1d "$ANSWERS"; exit "${code:-1}"\n'
            'fi\n'
            f'[ "$1" != new-session ] || exit {new_session_rc}\n',
        )
        _fake_tool(fake_bin, "sleep", 'printf "%s\\n" "$1" >> "$SLEEP_LOG"\n')
        _fake_tool(fake_bin, "timeout", 'printf "%s\\n" "$1" >> "$TIMEOUT_LOG"\nshift\nexec "$@"\n')
        _fake_tool(fake_bin, "systemd-notify", 'printf "systemd-notify\\n%s\\n--\\n" "$*" >> "$TMUX_LOG"\n')
    if secrets is not None:
        (tmp_path / ".config/dotfiles").mkdir(parents=True)
        secrets_file = tmp_path / ".config/dotfiles/secrets.env"
        secrets_file.write_text(secrets)
        secrets_file.chmod(secrets_mode)
    log = tmp_path / "tmux.log"
    launcher = launcher or Path(__file__).parent.parent / "bin" / "claude-foothold-launch"
    result = subprocess.run(
        [str(launcher), "--start", *args],
        env={"HOME": str(tmp_path), "PATH": str(fake_bin) if not with_tmux else f"{fake_bin}:/usr/bin:/bin",
             "XDG_RUNTIME_DIR": str(tmp_path / "run"), "TMUX_LOG": str(log),
             "ANSWERS": str(answers), "SLEEP_LOG": str(tmp_path / "sleep.log"), "TIMEOUT_LOG": str(tmp_path / "timeout.log")},
        capture_output=True, text=True, check=False, timeout=10,
    )
    calls = [c.split("\n") for c in log.read_text().split("--\n") if c] if log.exists() else []
    return result, calls


def _on_own_socket(calls):
    """The calls made on the session's own tmux server, without the `-S <socket>` prefix."""
    return [c[2:] for c in calls if c[0] == "-S"]


def _commands_run(calls):
    """The commands run on the session's own tmux server, and systemd-notify, in call order."""
    return [c[2] if c[0] == "-S" else c[0] for c in calls if c[0] in ("-S", "systemd-notify")]


def test_start_runs_every_tmux_command_on_the_sessions_own_socket(tmp_path):
    _, calls = _run_start(tmp_path, ["sess", "/w", "host"], session_checks=[False, True, True])
    tmux_calls = [c for c in calls if c[0] != "systemd-notify"]
    assert all(c[:2] == ["-S", str(tmp_path / "run/claude-foothold/sess")] for c in tmux_calls)
    assert len(tmux_calls) == 7


def test_start_keeps_the_socket_directory_private_to_the_user(tmp_path):
    _run_start(tmp_path, ["sess", "/w", "host"], session_checks=[False, True])
    assert (tmp_path / "run/claude-foothold").stat().st_mode & 0o777 == 0o700


def test_start_bounds_every_monitor_check_with_a_timeout(tmp_path):
    _run_start(tmp_path, ["sess", "/w", "host"], session_checks=[False, True, True, True])
    assert (tmp_path / "timeout.log").read_text().split() == ["5"] * 5


def test_start_creates_a_detached_session_in_the_directory_running_the_launcher(tmp_path):
    result, calls = _run_start(tmp_path, ["sess", "/work dir", "host", "burst"], session_checks=[False, True])
    launcher = str(Path(__file__).parent.parent / "bin" / "claude-foothold-launch")
    assert result.returncode == 0
    assert _on_own_socket(calls)[1][:-1] == ["new-session", "-d", "-s", "sess", "-c", "/work dir", launcher, "host", "burst"]


def test_start_keeps_running_until_its_session_ends(tmp_path):
    result, calls = _run_start(tmp_path, ["sess", "/w", "host"], session_checks=[False, True, True, True])
    assert result.returncode == 0
    assert _commands_run(calls) == ["has-session", "new-session", "has-session", "systemd-notify", *["has-session"] * 5]
    assert all(c[:3] == ["has-session", "-t", "=sess"] for c in _on_own_socket(calls) if c[0] == "has-session")
    assert len((tmp_path / "sleep.log").read_text().split()) == 5


def test_start_stays_active_through_two_failed_session_checks_in_a_row(tmp_path):
    checks = [False, True, True, False, False, True]
    result, calls = _run_start(tmp_path, ["sess", "/w", "host"], session_checks=checks)
    assert result.returncode == 0
    assert _commands_run(calls)[4:] == ["has-session"] * 7
    assert len((tmp_path / "sleep.log").read_text().split()) == 7


def test_start_records_in_the_journal_that_its_session_ended(tmp_path):
    result, _ = _run_start(tmp_path, ["sess", "/w", "host"], session_checks=[False, True])
    assert result.returncode == 0
    assert "claude-foothold-launch: session sess ended" in result.stderr


def test_start_still_starts_the_session_when_the_secrets_check_fails(tmp_path):
    launcher = _launcher_beside_a_failing_secrets_check(tmp_path)
    result, calls = _run_start(tmp_path, ["sess", "/w", "host"], session_checks=[False, True], launcher=launcher)
    assert result.returncode == 0
    assert "secrets check failed; starting anyway" in result.stderr
    assert _commands_run(calls) == ["has-session", "new-session", "has-session", "systemd-notify", *["has-session"] * 3]


def test_start_reports_ready_to_systemd_once_its_session_exists(tmp_path):
    _, calls = _run_start(tmp_path, ["sess", "/w", "host"], session_checks=[False, True])
    assert ["systemd-notify", "--ready", ""] in calls


def test_start_fails_without_reporting_ready_when_the_new_session_is_already_gone(tmp_path):
    result, calls = _run_start(tmp_path, ["sess", "/w", "host"], session_checks=[False, False])
    assert result.returncode == 1
    assert _commands_run(calls) == ["has-session", "new-session", "has-session"]
    assert "claude-foothold-launch: session sess ended before it was ready" in result.stderr


def test_start_waits_on_an_existing_session_without_creating_another(tmp_path):
    result, calls = _run_start(tmp_path, ["sess", "/w", "host"], session_checks=[True, True, True])
    assert result.returncode == 0
    assert _commands_run(calls) == ["has-session", "has-session", "systemd-notify", *["has-session"] * 4]


def test_start_rejects_a_wrong_argument_count(tmp_path):
    result, calls = _run_start(tmp_path, ["sess"], session_checks=[])
    assert result.returncode == 2
    assert calls == []


def test_start_fails_clearly_when_tmux_is_absent(tmp_path):
    result, _ = _run_start(tmp_path, ["sess", "/w", "host"], session_checks=[], with_tmux=False)
    assert result.returncode == 127
    assert "tmux not found" in result.stderr


def test_start_propagates_a_failing_new_session(tmp_path):
    result, calls = _run_start(tmp_path, ["sess", "/w", "host"], session_checks=[], new_session_rc=1)
    assert result.returncode == 1
    assert _commands_run(calls) == ["has-session", "new-session"]


def test_start_treats_a_failing_has_session_as_no_session(tmp_path):
    result, calls = _run_start(tmp_path, ["sess", "/w", "host"], session_checks=[False, True])
    assert result.returncode == 0
    assert _commands_run(calls) == ["has-session", "new-session", "has-session", "systemd-notify", *["has-session"] * 3]


def test_start_warns_to_stderr_about_a_missing_secrets_file_and_still_starts(tmp_path):
    result, calls = _run_start(tmp_path, ["sess", "/w", "host"], session_checks=[False, True])
    assert "secrets.env not found or unreadable" in result.stderr
    assert result.returncode == 0
    assert _commands_run(calls)[:4] == ["has-session", "new-session", "has-session", "systemd-notify"]


def test_start_warns_to_stderr_about_unsafe_secrets_and_still_starts(tmp_path):
    result, calls = _run_start(
        tmp_path, ["sess", "/w", "host"], session_checks=[False, True], secrets="A=b\n", secrets_mode=0o644,
    )
    assert "claude-env-load: secrets.env skipped: group/other can access it (mode 644)" in result.stderr
    assert result.returncode == 0
    assert "new-session" in _commands_run(calls)


def test_start_is_silent_about_a_safe_secrets_file(tmp_path):
    result, _ = _run_start(tmp_path, ["sess", "/w", "host"], session_checks=[False, True], secrets="A=b\n")
    assert result.stderr == "claude-foothold-launch: session sess ended\n"


OLD_UNIT = (
    "[Service]\nType=oneshot\nEnvironmentFile=-%h/.config/dotfiles/secrets.env\n"
    "ExecStart=/bin/sh -c 'tmux has-session -t =claude-foothold 2>/dev/null || exec tmux new-session -d "
    "-s claude-foothold -c \"%h/Workspace\" %h/.dotfiles/bin/claude-foothold-launch %H'\n"
)


def _assert_upgraded(unit, account, calls):
    text = unit.read_text()
    assert text == foothold.render_unit(account, PATH_ENTRIES)
    assert "EnvironmentFile" not in text
    assert "sh -c" not in text
    assert ("systemctl", "--user", "daemon-reload") in calls


def test_install_upgrades_the_previous_unit_text(tmp_path):
    unit = _installed_unit(tmp_path, content=OLD_UNIT)
    run, calls = _recording_run()
    _install(tmp_path, run=run)
    _assert_upgraded(unit, "main", calls)
    assert ENABLE["main"] in calls


def test_restart_upgrades_the_previous_unit_text_then_restarts(tmp_path):
    unit = _installed_unit(tmp_path, content=OLD_UNIT)
    run, calls = _recording_run()
    assert _restart(tmp_path, run=run) is True
    _assert_upgraded(unit, "main", calls)
    assert calls[-3:] == [RESTART, HAS_SESSION["main"], OLD_SESSION_END["main"]]


def test_launcher_runs_the_main_account_without_a_config_dir(tmp_path):
    assert _run_launcher(tmp_path, 'echo "[${CLAUDE_CONFIG_DIR-}]"', ["host"]) == "[]"


@pytest.mark.parametrize("account", foothold.ACCOUNTS)
def test_rendered_unit_hardcodes_no_home_directory(account):
    assert "/home/" not in foothold.render_unit(account, PATH_ENTRIES)


def test_install_writes_the_unit_enables_linger_and_starts_it(tmp_path):
    run, calls = _recording_run()
    _install(tmp_path, run=run)
    assert (tmp_path / "claude-foothold.service").is_file()
    assert calls == [
        ("loginctl", "enable-linger"),
        ("systemctl", "--user", "daemon-reload"),
        IS_ACTIVE,
        INVOCATION["main"],
        HAS_SESSION["main"],
        ENABLE["main"],
        (*START, "claude-foothold.service"),
        HAS_SESSION["main"],
        OLD_SESSION_END["main"],
    ]


def test_install_ends_the_old_session_from_the_service_managers_environment_not_the_callers_tmux(
    tmp_path, monkeypatch,
):
    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/claude-foothold,1,0")
    run, calls = _recording_run()
    assert _install(tmp_path, run=run) is True
    assert calls[-1] == OLD_SESSION_END["main"]
    assert not any(call[:2] == ("tmux", "kill-session") for call in calls)


def _inside_session(monkeypatch, server, session, failing=()):
    monkeypatch.setenv("TMUX", f"/tmp/tmux-1000/{server},123,4")
    monkeypatch.setenv("TMUX_PANE", "%7")
    calls = []

    def run(argv, **_):
        calls.append(tuple(argv))
        current = f"{session}\n" if tuple(argv[:2]) == ("tmux", "display-message") else _stdout(argv)
        code = 1 if tuple(argv) in failing else 0
        return subprocess.CompletedProcess(argv, code, stdout=current, stderr=_absent_stderr(argv, code))

    return run, calls


def _inside_default_server_session(monkeypatch, session, failing=()):
    return _inside_session(monkeypatch, "default", session, failing)


def test_install_defers_ending_the_old_session_running_dfctl_and_says_how_to_end_it(tmp_path, monkeypatch, capsys):
    run, calls = _inside_default_server_session(monkeypatch, "claude-foothold")
    assert _install(tmp_path, run=run) is False
    assert OLD_SESSION_END["main"] not in calls
    assert ("tmux", "display-message", "-p", "-t", "%7", "#{session_name}") in calls
    out = capsys.readouterr().out
    assert "Deferred" in out
    assert "tmux -L default kill-session -t =claude-foothold" in out


def test_install_ends_the_old_session_when_dfctl_runs_in_another_default_server_session(tmp_path, monkeypatch):
    run, calls = _inside_default_server_session(monkeypatch, "work")
    assert _install(tmp_path, run=run) is True
    assert calls[-1] == OLD_SESSION_END["main"]


def test_install_ends_the_old_session_when_dfctl_runs_on_another_tmux_server(tmp_path, monkeypatch):
    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/claude-foothold,123,4")
    monkeypatch.setenv("TMUX_PANE", "%7")
    run, calls = _recording_run()
    assert _install(tmp_path, run=run) is True
    assert not any(call[:2] == ("tmux", "display-message") for call in calls)
    assert calls[-1] == OLD_SESSION_END["main"]


def test_install_defers_ending_the_old_session_when_tmux_names_no_pane(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/default,123,4")
    run, calls = _recording_run()
    assert _install(tmp_path, run=run) is False
    assert OLD_SESSION_END["main"] not in calls
    assert "Deferred" in capsys.readouterr().out


def test_install_defers_ending_the_old_session_when_the_session_lookup_fails(tmp_path, monkeypatch):
    lookup = ("tmux", "display-message", "-p", "-t", "%7", "#{session_name}")
    run, calls = _inside_default_server_session(monkeypatch, "claude-foothold", failing=(lookup,))
    assert _install(tmp_path, run=run) is False
    assert OLD_SESSION_END["main"] not in calls


def test_install_fails_and_says_how_to_end_an_old_session_that_outlives_its_kill(tmp_path, capsys):
    run, calls = _failing_run(OLD_SESSION_END["main"])
    assert _install(tmp_path, run=run) is False
    assert calls[-2:] == [OLD_SESSION_END["main"], OLD_SESSION_CHECK["main"]]
    assert "tmux -L default kill-session -t =claude-foothold" in capsys.readouterr().out


def test_install_succeeds_when_the_old_session_kill_fails_because_no_old_session_exists(tmp_path):
    run, _ = _failing_run(OLD_SESSION_END["main"], OLD_SESSION_CHECK["main"])
    assert _install(tmp_path, run=run) is True


def test_install_leaves_the_old_session_alone_when_enabling_fails(tmp_path):
    run, calls = _failing_run(ENABLE["main"])
    assert _install(tmp_path, run=run) is False
    assert OLD_SESSION_END["main"] not in calls


def test_restart_leaves_the_old_session_alone_when_the_restart_fails_and_the_unit_is_not_up(tmp_path):
    _installed_unit(tmp_path)
    run, calls = _failing_run(RESTART, IS_ACTIVE)
    assert _restart(tmp_path, run=run) is False
    assert OLD_SESSION_END["main"] not in calls


def test_restart_from_inside_the_old_main_session_still_ends_the_old_burst_session(tmp_path, monkeypatch):
    _installed_unit(tmp_path, "main")
    _installed_unit(tmp_path, "burst")
    run, calls = _inside_default_server_session(monkeypatch, "claude-foothold")
    assert foothold.restart_footholds(
        Logger(dry_run=False), unit_dir=tmp_path, run=run, path_entries=PATH_ENTRIES,
    ) is False
    assert OLD_SESSION_END["main"] not in calls
    assert OLD_SESSION_END["burst"] in calls


def test_restart_from_inside_the_footholds_own_session_ends_the_old_session_before_the_restart_ends_this_one(
    tmp_path, monkeypatch, capsys,
):
    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/claude-foothold,123,4")
    _installed_unit(tmp_path)
    run, calls = _recording_run()
    _restart(tmp_path, run=run)
    assert calls == [PROBE, RELOAD, OLD_SESSION_END["main"], RESTART]
    assert "this command runs inside claude-foothold, so the restart ends this session" in capsys.readouterr().out


def test_restart_from_another_session_on_the_footholds_own_server_ends_the_old_session_after_the_restart(
    tmp_path, monkeypatch,
):
    _installed_unit(tmp_path)
    run, calls = _inside_session(monkeypatch, "claude-foothold", "work")
    assert _restart(tmp_path, run=run) is True
    assert [call for call in calls if call[0] != "tmux"] == [PROBE, RELOAD, RESTART, OLD_SESSION_END["main"]]
    assert calls.index(HAS_SESSION["main"]) < calls.index(OLD_SESSION_END["main"])


def test_restart_from_inside_the_burst_footholds_session_ends_every_old_session_first(tmp_path, monkeypatch):
    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/claude-foothold-burst,123,4")
    _installed_unit(tmp_path, "main")
    _installed_unit(tmp_path, "burst")
    run, calls = _recording_run()
    foothold.restart_footholds(Logger(dry_run=False), unit_dir=tmp_path, run=run, path_entries=PATH_ENTRIES)
    assert calls[-5:] == [
        RESTART, HAS_SESSION["main"], OLD_SESSION_END["main"], OLD_SESSION_END["burst"],
        (*RESTART[:-1], "claude-foothold-burst.service"),
    ]


def test_retire_leaves_the_foothold_this_command_runs_in_and_says_how_to_retire_it(tmp_path, monkeypatch, capsys):
    _install(tmp_path)
    run, calls = _inside_session(monkeypatch, "claude-foothold", "claude-foothold")
    foothold.retire_foothold(Logger(dry_run=False), "main", unit_dir=tmp_path, run=run)
    assert calls == [("tmux", "display-message", "-p", "-t", "%7", "#{session_name}")]
    assert (tmp_path / "claude-foothold.service").is_file()
    assert "run `dfctl apply` again from outside it" in capsys.readouterr().out


def test_retire_retires_the_foothold_when_this_command_runs_in_another_session_on_its_server(tmp_path, monkeypatch):
    _install(tmp_path)
    run, calls = _inside_session(monkeypatch, "claude-foothold", "work")
    foothold.retire_foothold(Logger(dry_run=False), "main", unit_dir=tmp_path, run=run)
    assert ("systemctl", "--user", "disable", "--now", "claude-foothold.service") in calls
    assert not (tmp_path / "claude-foothold.service").exists()


def test_retire_dry_run_warns_instead_of_promising_to_retire_the_foothold_this_command_runs_in(
    tmp_path, monkeypatch, capsys,
):
    _install(tmp_path)
    run, _ = _inside_session(monkeypatch, "claude-foothold", "claude-foothold")
    foothold.retire_foothold(Logger(dry_run=True), "main", unit_dir=tmp_path, run=run)
    out = capsys.readouterr().out
    assert "Would retire" not in out
    assert "Leaving claude-foothold.service" in out


def test_retire_leaves_the_old_default_server_session_this_command_runs_in(tmp_path, monkeypatch):
    _install(tmp_path)
    run, calls = _inside_default_server_session(monkeypatch, "claude-foothold")
    foothold.retire_foothold(Logger(dry_run=False), "main", unit_dir=tmp_path, run=run)
    assert not any("disable" in call for call in calls)
    assert (tmp_path / "claude-foothold.service").is_file()


def test_retire_legacy_leaves_the_legacy_session_this_command_runs_in(tmp_path, monkeypatch):
    (tmp_path / "claude-foothold-work.service").write_text("old")
    run, calls = _inside_default_server_session(monkeypatch, "claude-foothold-work")
    foothold.retire_legacy_footholds(Logger(dry_run=False), unit_dir=tmp_path, run=run)
    assert not any("disable" in call for call in calls)
    assert (tmp_path / "claude-foothold-work.service").is_file()


def test_retire_still_retires_a_foothold_other_than_the_one_this_command_runs_in(tmp_path, monkeypatch):
    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/claude-foothold,123,4")
    _install(tmp_path, account="burst", burst_dir=_logged_in_burst(tmp_path))
    run, calls = _recording_run()
    foothold.retire_foothold(Logger(dry_run=False), "burst", unit_dir=tmp_path, run=run)
    assert ("systemctl", "--user", "disable", "--now", "claude-foothold-burst.service") in calls
    assert not (tmp_path / "claude-foothold-burst.service").exists()


def test_install_starts_the_unit_outside_every_foothold_session(tmp_path):
    run, calls = _recording_run()
    _install(tmp_path, run=run)
    assert not any(call[:2] == ("systemctl", "--user") and "start" in call for call in calls)
    assert (*START, "claude-foothold.service") in calls


def test_install_names_the_attach_command_of_the_footholds_own_server(tmp_path, capsys):
    foothold.install_foothold(
        Logger(dry_run=False, verbosity=1), "main", unit_dir=tmp_path, run=_recording_run()[0],
        burst_dir=tmp_path / "no-burst", path_entries=PATH_ENTRIES,
    )
    assert f"Installed claude-foothold.service; attach with `tmux -S {SOCKET['main']} attach`." in capsys.readouterr().out


def test_install_does_not_start_when_enabling_fails(tmp_path):
    run, calls = _failing_run(ENABLE["main"])
    assert _install(tmp_path, run=run) is False
    assert (*START, "claude-foothold.service") not in calls


def test_install_stops_a_unit_left_active_without_its_session_before_starting_it(tmp_path):
    run, calls = _sessionless_until_started("main")
    assert _install(tmp_path, run=run) is True
    assert calls[-11:] == [
        IS_ACTIVE,
        INVOCATION["main"],
        *MISSING_SESSION_CHECKS["main"],
        INVOCATION["main"],
        SESSIONLESS_STOP,
        ENABLE["main"],
        (*START, "claude-foothold.service"),
        HAS_SESSION["main"],
        OLD_SESSION_END["main"],
    ]


def test_install_fails_and_keeps_the_old_session_when_the_started_unit_has_no_session(tmp_path, capsys):
    run, calls = _failing_run(HAS_SESSION["main"])
    assert _install(tmp_path, run=run) is False
    assert calls[-2:] == [(*START, "claude-foothold.service"), HAS_SESSION["main"]]
    assert "its tmux session claude-foothold is missing" in capsys.readouterr().out


def test_install_warns_and_fails_when_a_session_check_times_out(tmp_path, capsys):
    def run(argv, **kwargs):
        if tuple(argv) == HAS_SESSION["main"]:
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    assert _install(tmp_path, run=run) is False
    assert "Could not set up claude-foothold.service" in capsys.readouterr().out


def test_install_fails_and_names_the_unit_when_stopping_a_sessionless_unit_fails(tmp_path, capsys):
    run, calls = _failing_run(HAS_SESSION["main"], SESSIONLESS_STOP)
    assert _install(tmp_path, run=run) is False
    assert calls[-1] == SESSIONLESS_STOP
    assert "claude-foothold.service" in capsys.readouterr().out


def test_install_neither_stops_nor_starts_the_unit_when_the_reload_fails(tmp_path):
    run, calls = _failing_run(RELOAD)
    assert _install(tmp_path, run=run) is False
    assert calls == [("loginctl", "enable-linger"), RELOAD]


def test_install_never_stops_the_unit_while_this_command_runs_on_its_server_in_an_unknown_session(
    tmp_path, monkeypatch, capsys,
):
    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/claude-foothold,123,4")
    run, calls = _failing_run(HAS_SESSION["main"])
    assert _install(tmp_path, run=run) is False
    assert SESSIONLESS_STOP not in calls
    assert (*START, "claude-foothold.service") not in calls
    assert "run it again from outside claude-foothold" in capsys.readouterr().out


def test_install_still_starts_the_unit_when_enabling_linger_fails(tmp_path):
    run, calls = _failing_run(("loginctl", "enable-linger"))
    assert _install(tmp_path, run=run) is False
    assert (*START, "claude-foothold.service") in calls


def test_install_skips_the_burst_unit_until_the_burst_account_has_logged_in(tmp_path, capsys):
    run, calls = _recording_run()
    assert _install(tmp_path, account="burst", run=run) is False
    assert calls == []
    assert not (tmp_path / "claude-foothold-burst.service").exists()
    assert "cl start --burst" in capsys.readouterr().out


def test_install_sets_up_the_burst_unit_once_logged_in(tmp_path):
    run, calls = _recording_run()
    assert _install(tmp_path, account="burst", run=run, burst_dir=_logged_in_burst(tmp_path)) is True
    assert (tmp_path / "claude-foothold-burst.service").read_text() == foothold.render_unit("burst", PATH_ENTRIES)
    assert calls[-4:] == [
        ENABLE["burst"], (*START, "claude-foothold-burst.service"), HAS_SESSION["burst"], OLD_SESSION_END["burst"],
    ]


def test_install_is_idempotent(tmp_path):
    _install(tmp_path)
    unit = tmp_path / "claude-foothold.service"
    os.utime(unit, ns=(0, 0))
    _install(tmp_path)
    assert unit.stat().st_mtime_ns == 0


def test_install_rewrites_a_stale_unit(tmp_path):
    unit = tmp_path / "claude-foothold.service"
    unit.write_text("stale")
    _install(tmp_path)
    assert "stale" not in unit.read_text()


def test_retire_disables_ends_the_session_and_removes_the_unit(tmp_path):
    _install(tmp_path, account="burst", burst_dir=_logged_in_burst(tmp_path))
    run, calls = _recording_run()
    foothold.retire_foothold(Logger(dry_run=False), "burst", unit_dir=tmp_path, run=run)
    assert calls == [
        ("systemctl", "--user", "disable", "--now", "claude-foothold-burst.service"),
        ("tmux", "-S", SOCKET["burst"], "kill-session", "-t", "=claude-foothold-burst"),
        OLD_SESSION_END["burst"],
        ("systemctl", "--user", "daemon-reload"),
    ]
    assert not (tmp_path / "claude-foothold-burst.service").exists()


def test_retire_is_a_no_op_without_that_unit(tmp_path):
    run, calls = _recording_run()
    foothold.retire_foothold(Logger(dry_run=False), "main", unit_dir=tmp_path, run=run)
    assert calls == []


def test_retire_dry_run_changes_nothing(tmp_path):
    _install(tmp_path)
    run, calls = _recording_run()
    foothold.retire_foothold(Logger(dry_run=True), "main", unit_dir=tmp_path, run=run)
    assert calls == []
    assert (tmp_path / "claude-foothold.service").is_file()


def test_retire_legacy_removes_every_preset_named_unit_and_session(tmp_path):
    for preset in ("work", "homelab"):
        (tmp_path / f"claude-foothold-{preset}.service").write_text("old")
    run, calls = _recording_run()
    foothold.retire_legacy_footholds(Logger(dry_run=False), unit_dir=tmp_path, run=run)
    for preset in ("work", "homelab"):
        kill = (*BOUNDED_OUTSIDE_SESSIONS, "tmux", "-L", "default", "kill-session", "-t", f"=claude-foothold-{preset}")
        assert kill in calls
    assert _units(tmp_path) == []


def test_retire_legacy_never_touches_an_account_unit(tmp_path):
    _installed_unit(tmp_path, "main")
    _installed_unit(tmp_path, "burst")
    run, calls = _recording_run()
    foothold.retire_legacy_footholds(Logger(dry_run=False), unit_dir=tmp_path, run=run)
    assert calls == []
    assert _units(tmp_path) == ["claude-foothold-burst.service", "claude-foothold.service"]


def _sync(tmp_path, wanted, run=None, burst_dir=None):
    run = run or _recording_run()[0]
    foothold.sync_footholds(
        Logger(dry_run=False), wanted, unit_dir=tmp_path, run=run, burst_dir=burst_dir or tmp_path / "no-burst",
        path_entries=PATH_ENTRIES,
    )


def _units(tmp_path):
    return sorted(p.name for p in tmp_path.glob("*.service"))


def test_sync_installs_both_accounts_and_retires_the_legacy_unit(tmp_path):
    (tmp_path / "claude-foothold-homelab.service").write_text("old")
    _sync(tmp_path, ("main", "burst"), burst_dir=_logged_in_burst(tmp_path))
    assert _units(tmp_path) == ["claude-foothold-burst.service", "claude-foothold.service"]


def test_sync_without_a_burst_login_still_installs_main_and_retires_the_legacy_unit(tmp_path):
    (tmp_path / "claude-foothold-homelab.service").write_text("old")
    _sync(tmp_path, ("main", "burst"))
    assert _units(tmp_path) == ["claude-foothold.service"]


def test_sync_with_no_footholds_retires_every_unit(tmp_path):
    for name in ("claude-foothold.service", "claude-foothold-burst.service", "claude-foothold-work.service"):
        (tmp_path / name).write_text("old")
    _sync(tmp_path, ())
    assert _units(tmp_path) == []


def test_sync_keeps_the_legacy_unit_when_main_fails_to_install(tmp_path):
    (tmp_path / "claude-foothold-homelab.service").write_text("old")
    _sync(tmp_path, ("main",), run=_recording_run(returncode=1, fail_on="systemctl")[0])
    assert "claude-foothold-homelab.service" in _units(tmp_path)


def test_sync_keeps_the_legacy_unit_when_a_burst_only_preset_cannot_start_burst(tmp_path):
    (tmp_path / "claude-foothold-homelab.service").write_text("old")
    _sync(tmp_path, ("burst",))
    assert _units(tmp_path) == ["claude-foothold-homelab.service"]


def test_sync_retires_the_legacy_unit_once_a_burst_only_preset_starts_burst(tmp_path):
    (tmp_path / "claude-foothold-homelab.service").write_text("old")
    _sync(tmp_path, ("burst",), burst_dir=_logged_in_burst(tmp_path))
    assert _units(tmp_path) == ["claude-foothold-burst.service"]


def test_a_legacy_unit_left_by_a_failed_install_is_retired_on_a_later_one(tmp_path):
    (tmp_path / "claude-foothold-oldpreset.service").write_text("old")
    _sync(tmp_path, ("burst",))
    assert "claude-foothold-oldpreset.service" in _units(tmp_path)
    _sync(tmp_path, ("burst",), burst_dir=_logged_in_burst(tmp_path))
    assert _units(tmp_path) == ["claude-foothold-burst.service"]


def test_sync_warns_about_an_unknown_account(tmp_path, capsys):
    _sync(tmp_path, ("main", "spare"))
    assert "Unknown foothold account 'spare'" in capsys.readouterr().out


def test_restart_footholds_restarts_every_installed_unit(tmp_path):
    _installed_unit(tmp_path, "main")
    _installed_unit(tmp_path, "burst")
    run, calls = _recording_run()
    assert foothold.restart_footholds(
        Logger(dry_run=False), unit_dir=tmp_path, run=run, path_entries=PATH_ENTRIES,
    ) is True
    # One call, so a restart issued from inside the main session still reaches the burst unit.
    assert calls == [
        PROBE, RELOAD, (*RESTART, "claude-foothold-burst.service"), HAS_SESSION["main"], HAS_SESSION["burst"],
        OLD_SESSION_END["main"], OLD_SESSION_END["burst"],
    ]


def test_restart_footholds_fails_when_none_is_installed(tmp_path, capsys):
    run, calls = _recording_run()
    assert foothold.restart_footholds(
        Logger(dry_run=False), unit_dir=tmp_path, run=run, path_entries=PATH_ENTRIES,
    ) is False
    assert calls == []
    assert "No foothold is installed" in capsys.readouterr().out


def _act(action, tmp_path, account="all", dry_run=False, run=None, **kwargs):
    run = run or _recording_run()[0]
    return action(Logger(dry_run=dry_run), unit_dir=tmp_path, run=run, account=account, **kwargs)


STOP = ("systemd-run", "--user", "--wait", "--collect", "--quiet", "--", "systemctl", "--user", "stop")
START = ("systemd-run", "--user", "--wait", "--collect", "--quiet", "--", "systemctl", "--user", "start")


def test_restart_footholds_restarts_only_the_named_account(tmp_path):
    _installed_unit(tmp_path, "main")
    _installed_unit(tmp_path, "burst")
    run, calls = _recording_run()
    assert _act(foothold.restart_footholds, tmp_path, "burst", run=run, path_entries=PATH_ENTRIES) is True
    assert calls == [
        PROBE, RELOAD, (*RESTART[:-1], "claude-foothold-burst.service"), HAS_SESSION["burst"],
        OLD_SESSION_END["burst"],
    ]


def test_start_footholds_rewrites_a_stale_unit_then_starts_every_installed_one(tmp_path):
    stale = _installed_unit(tmp_path, "main", content="[Service]\nExecStart=old\n")
    _installed_unit(tmp_path, "burst")
    run, calls = _recording_run()
    assert _act(foothold.start_footholds, tmp_path, run=run, path_entries=PATH_ENTRIES) is True
    assert stale.read_text() == foothold.render_unit("main", PATH_ENTRIES)
    assert calls == [
        RELOAD, IS_ACTIVE, INVOCATION["main"], HAS_SESSION["main"],
        IS_ACTIVE_BURST, INVOCATION["burst"], HAS_SESSION["burst"],
        (*START, "claude-foothold.service", "claude-foothold-burst.service"),
        HAS_SESSION["main"], HAS_SESSION["burst"],
        OLD_SESSION_END["main"], OLD_SESSION_END["burst"],
    ]


def test_start_footholds_skips_an_account_that_is_not_installed(tmp_path):
    _installed_unit(tmp_path, "main")
    run, calls = _recording_run()
    assert _act(foothold.start_footholds, tmp_path, run=run, path_entries=PATH_ENTRIES) is True
    assert calls == [
        RELOAD, IS_ACTIVE, INVOCATION["main"], HAS_SESSION["main"], (*START, "claude-foothold.service"),
        HAS_SESSION["main"], OLD_SESSION_END["main"],
    ]


def test_start_footholds_stops_a_unit_left_active_without_its_session_so_the_start_runs_it(tmp_path):
    _installed_unit(tmp_path, "main")
    _installed_unit(tmp_path, "burst")
    run, calls = _sessionless_until_started("main")
    assert _act(foothold.start_footholds, tmp_path, run=run, path_entries=PATH_ENTRIES) is True
    assert calls == [
        RELOAD, IS_ACTIVE, INVOCATION["main"], *MISSING_SESSION_CHECKS["main"],
        IS_ACTIVE_BURST, INVOCATION["burst"], HAS_SESSION["burst"],
        INVOCATION["main"], SESSIONLESS_STOP,
        (*START, "claude-foothold.service", "claude-foothold-burst.service"),
        HAS_SESSION["main"], HAS_SESSION["burst"],
        OLD_SESSION_END["main"], OLD_SESSION_END["burst"],
    ]


def test_start_footholds_fails_when_a_started_unit_has_no_session(tmp_path, capsys):
    _installed_unit(tmp_path, "main")
    results = iter([0, 1])

    def run(argv, **_):
        code = next(results) if tuple(argv) == HAS_SESSION["main"] else 0
        return subprocess.CompletedProcess(argv, code, stdout=_stdout(argv), stderr="")

    assert _act(foothold.start_footholds, tmp_path, run=run, path_entries=PATH_ENTRIES) is False
    out = capsys.readouterr().out
    assert "its tmux session claude-foothold is missing" in out
    assert "Started" not in out


def test_start_footholds_fails_when_a_session_check_times_out(tmp_path, capsys):
    _installed_unit(tmp_path, "main")

    def run(argv, **kwargs):
        if tuple(argv) == HAS_SESSION["main"]:
            raise subprocess.TimeoutExpired(argv, kwargs["timeout"])
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    assert _act(foothold.start_footholds, tmp_path, run=run, path_entries=PATH_ENTRIES) is False
    assert "its tmux session claude-foothold is missing or unreadable" in capsys.readouterr().out


def test_start_footholds_keeps_a_unit_running_when_a_later_session_check_finds_its_session(tmp_path):
    _installed_unit(tmp_path, "main")
    results = iter([1, 1, 0, 0])

    def run(argv, **_):
        calls.append(tuple(argv))
        returncode = next(results) if tuple(argv) == HAS_SESSION["main"] else 0
        return subprocess.CompletedProcess(argv, returncode, stdout=_stdout(argv), stderr=_absent_stderr(argv, returncode))

    calls = []
    assert _act(foothold.start_footholds, tmp_path, run=run, path_entries=PATH_ENTRIES) is True
    assert calls == [
        RELOAD, IS_ACTIVE, INVOCATION["main"], HAS_SESSION["main"], HAS_SESSION["main"], HAS_SESSION["main"],
        (*START, "claude-foothold.service"), HAS_SESSION["main"],
        OLD_SESSION_END["main"],
    ]


def _sessionless_until_started(account):
    """A run whose has-session misses the account's session three times, then finds it, as after a start."""
    answers = iter([1, 1, 1])
    calls = []

    def run(argv, **_):
        calls.append(tuple(argv))
        code = next(answers, 0) if tuple(argv) == HAS_SESSION[account] else 0
        return subprocess.CompletedProcess(argv, code, stdout=_stdout(argv), stderr=_absent_stderr(argv, code))

    return run, calls


def _absent_stderr(argv, code):
    checks = (*OLD_SESSION_CHECK.values(), *HAS_SESSION.values())
    return "no server running on /tmp/tmux-1000/default" if code == 1 and tuple(argv) in checks else ""


def _failing_run(*failing):
    calls = []

    def run(argv, **_):
        calls.append(tuple(argv))
        code = 1 if tuple(argv) in failing else 0
        return subprocess.CompletedProcess(argv, code, stdout=_stdout(argv), stderr=_absent_stderr(argv, code))

    return run, calls


SESSIONLESS_STOP = (*STOP, "claude-foothold.service")
IS_ACTIVE = ("systemctl", "--user", "is-active", "--quiet", "claude-foothold.service")
IS_ACTIVE_BURST = ("systemctl", "--user", "is-active", "--quiet", "claude-foothold-burst.service")


def test_start_footholds_never_stops_the_unit_whose_session_runs_this_command_when_its_checks_miss(
    tmp_path, monkeypatch,
):
    _installed_unit(tmp_path, "main")
    run, calls = _inside_session(monkeypatch, "claude-foothold", "claude-foothold", failing=(HAS_SESSION["main"],))
    assert _act(foothold.start_footholds, tmp_path, run=run, path_entries=PATH_ENTRIES) is False
    assert SESSIONLESS_STOP not in calls
    assert (*START, "claude-foothold.service") not in calls


def test_start_footholds_defers_and_prints_no_result_when_this_command_runs_in_the_sessionless_old_session(
    tmp_path, monkeypatch, capsys,
):
    _installed_unit(tmp_path, "main")
    run, calls = _inside_default_server_session(monkeypatch, "claude-foothold", failing=(HAS_SESSION["main"],))
    assert _act(foothold.start_footholds, tmp_path, run=run, path_entries=PATH_ENTRIES) is False
    out = capsys.readouterr().out
    assert "Deferred claude-foothold.service" in out
    assert "run it again from outside claude-foothold" in out
    assert "Started" not in out
    assert "attach" not in out
    assert (*START, "claude-foothold.service") not in calls


def test_start_footholds_defers_when_this_command_runs_on_the_units_server_without_a_pane(tmp_path, monkeypatch):
    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/claude-foothold,123,4")
    _installed_unit(tmp_path, "main")
    run, calls = _failing_run(HAS_SESSION["main"])
    assert _act(foothold.start_footholds, tmp_path, run=run, path_entries=PATH_ENTRIES) is False
    assert SESSIONLESS_STOP not in calls


def test_start_footholds_still_stops_a_sessionless_unit_when_this_command_runs_in_another_session_on_its_server(
    tmp_path, monkeypatch,
):
    _installed_unit(tmp_path, "main")
    run, calls = _inside_session(monkeypatch, "claude-foothold", "work", failing=(HAS_SESSION["main"],))
    assert _act(foothold.start_footholds, tmp_path, run=run, path_entries=PATH_ENTRIES) is False
    assert SESSIONLESS_STOP in calls
    assert (*START, "claude-foothold.service") in calls


def test_start_footholds_does_not_start_when_stopping_a_sessionless_unit_fails(tmp_path, capsys):
    _installed_unit(tmp_path, "main")
    run, calls = _failing_run(HAS_SESSION["main"], SESSIONLESS_STOP)
    assert _act(foothold.start_footholds, tmp_path, run=run, path_entries=PATH_ENTRIES) is False
    assert calls == [RELOAD, IS_ACTIVE, INVOCATION["main"], *MISSING_SESSION_CHECKS["main"], INVOCATION["main"],
                     SESSIONLESS_STOP]
    assert "Started" not in capsys.readouterr().out


def test_start_footholds_says_which_unit_it_stops_and_why(tmp_path, capsys):
    _installed_unit(tmp_path, "main")
    run, _ = _sessionless_until_started("main")
    assert _act(foothold.start_footholds, tmp_path, run=run, path_entries=PATH_ENTRIES) is True
    assert "Stopping claude-foothold.service: its tmux session claude-foothold is gone." in capsys.readouterr().out


@pytest.mark.parametrize("account", foothold.ACCOUNTS)
def test_session_check_asks_the_footholds_own_tmux_server(tmp_path, account):
    _installed_unit(tmp_path, account)
    run, calls = _recording_run()
    _act(foothold.start_footholds, tmp_path, account, run=run, path_entries=PATH_ENTRIES)
    assert HAS_SESSION[account] in calls


@pytest.mark.parametrize("content", ["stale", None])
def test_start_footholds_does_not_start_when_the_reload_fails(tmp_path, content):
    _installed_unit(tmp_path, content=content)
    run, calls = _recording_run(returncode=1, fail_on="systemctl")
    assert _act(foothold.start_footholds, tmp_path, run=run, path_entries=PATH_ENTRIES) is False
    assert calls == [RELOAD]


def test_start_footholds_fails_when_systemctl_fails(tmp_path):
    _installed_unit(tmp_path, "main")
    calls = []

    def run(argv, **_):
        calls.append(tuple(argv))
        code = 1 if "start" in argv or "is-active" in argv else 0
        return subprocess.CompletedProcess(argv, code, stdout="", stderr="")

    assert _act(foothold.start_footholds, tmp_path, run=run, path_entries=PATH_ENTRIES) is False
    assert (*START, "claude-foothold.service") in calls
    assert OLD_SESSION_END["main"] not in calls


def test_stop_footholds_stops_through_a_transient_unit_and_keeps_the_unit_files(tmp_path):
    _installed_unit(tmp_path, "main")
    _installed_unit(tmp_path, "burst")
    run, calls = _failing_run(HAS_SESSION["main"], HAS_SESSION["burst"])
    assert _act(foothold.stop_footholds, tmp_path, run=run) is True
    assert calls == [
        OLD_SESSION_END["main"], OLD_SESSION_END["burst"],
        (*STOP, "claude-foothold.service", "claude-foothold-burst.service"),
        HAS_SESSION["main"], HAS_SESSION["burst"],
    ]
    assert _units(tmp_path) == ["claude-foothold-burst.service", "claude-foothold.service"]


def test_stop_footholds_stops_only_the_named_account(tmp_path):
    _installed_unit(tmp_path, "main")
    _installed_unit(tmp_path, "burst")
    run, calls = _failing_run(HAS_SESSION["main"])
    assert _act(foothold.stop_footholds, tmp_path, "main", run=run) is True
    assert calls == [OLD_SESSION_END["main"], (*STOP, "claude-foothold.service"), HAS_SESSION["main"]]


def test_stop_footholds_confirms_each_session_ended_after_the_stop(tmp_path):
    _installed_unit(tmp_path, "main")
    run, calls = _failing_run(HAS_SESSION["main"])
    assert _act(foothold.stop_footholds, tmp_path, "main", run=run) is True
    assert calls == [OLD_SESSION_END["main"], (*STOP, "claude-foothold.service"), HAS_SESSION["main"]]


def test_stop_footholds_warns_and_fails_when_a_session_outlives_the_stop(tmp_path, capsys):
    _installed_unit(tmp_path, "main")
    run, _ = _recording_run()
    assert _act(foothold.stop_footholds, tmp_path, "main", run=run) is False
    kill = f"tmux -S {SOCKET['main']} kill-session -t =claude-foothold"
    assert kill in capsys.readouterr().out


def test_stop_footholds_does_not_call_a_session_ended_on_a_permission_error(tmp_path):
    _installed_unit(tmp_path, "main")
    denied = "error connecting to /run/user/1000/claude-foothold/claude-foothold (Permission denied)"
    run, _ = _answering({HAS_SESSION["main"]: (1, denied)})
    assert _act(foothold.stop_footholds, tmp_path, "main", run=run) is False


def test_stop_footholds_checks_nothing_when_the_stop_itself_fails(tmp_path):
    _installed_unit(tmp_path, "main")
    run, calls = _failing_run((*STOP, "claude-foothold.service"))
    assert _act(foothold.stop_footholds, tmp_path, "main", run=run) is False
    assert HAS_SESSION["main"] not in calls


def test_stop_footholds_fails_when_systemd_run_fails(tmp_path):
    _installed_unit(tmp_path, "main")
    assert _act(foothold.stop_footholds, tmp_path, run=_recording_run(returncode=1)[0]) is False


@pytest.mark.parametrize("action", [foothold.start_footholds, foothold.stop_footholds, foothold.restart_footholds])
def test_a_named_account_that_is_not_installed_fails_without_running_anything(tmp_path, capsys, action):
    _installed_unit(tmp_path, "main")
    run, calls = _recording_run()
    extra = {} if action is foothold.stop_footholds else {"path_entries": PATH_ENTRIES}
    assert _act(action, tmp_path, "burst", run=run, **extra) is False
    assert calls == []
    assert "claude-foothold-burst.service is not installed" in capsys.readouterr().out


@pytest.mark.parametrize(("action", "result"), [
    (foothold.start_footholds, f"Started claude-foothold.service; attach with `tmux -S {SOCKET['main']} attach`."),
    (foothold.stop_footholds, "Stopped claude-foothold.service;"),
    (foothold.restart_footholds, f"Restarted claude-foothold.service; attach with `tmux -S {SOCKET['main']} attach`."),
])
def test_each_action_prints_its_result_without_verbose(tmp_path, capsys, action, result):
    _installed_unit(tmp_path, "main")
    extra = {"run": _failing_run(HAS_SESSION["main"])[0]} if action is foothold.stop_footholds else {"path_entries": PATH_ENTRIES}
    assert _act(action, tmp_path, "main", **extra) is True
    assert result in capsys.readouterr().out


@pytest.mark.parametrize(("action", "verb"), [
    (foothold.start_footholds, "start"), (foothold.stop_footholds, "stop"), (foothold.restart_footholds, "restart"),
])
def test_each_action_warns_and_prints_no_result_when_a_command_cannot_launch(tmp_path, capsys, action, verb):
    _installed_unit(tmp_path, "main")

    def run(argv, **_):
        raise PermissionError("denied")

    extra = {} if action is foothold.stop_footholds else {"path_entries": PATH_ENTRIES}
    assert _act(action, tmp_path, "main", run=run, **extra) is False
    out = capsys.readouterr().out
    assert f"Could not {verb} claude-foothold.service: denied" in out
    assert "claude-foothold.service;" not in out


@pytest.mark.parametrize("action", [foothold.start_footholds, foothold.stop_footholds])
def test_start_and_stop_dry_run_change_nothing(tmp_path, action):
    stale = _installed_unit(tmp_path, "main", content="old")
    run, calls = _recording_run()
    extra = {} if action is foothold.stop_footholds else {"path_entries": PATH_ENTRIES}
    assert _act(action, tmp_path, dry_run=True, run=run, **extra) is True
    assert calls == []
    assert stale.read_text() == "old"


def test_dry_run_changes_nothing(tmp_path, capsys):
    run, calls = _recording_run()
    _install(tmp_path, dry_run=True, run=run)
    assert calls == []
    assert list(tmp_path.iterdir()) == []
    assert "claude-foothold.service" in capsys.readouterr().out


@pytest.mark.parametrize("tool", foothold.REQUIRED_TOOLS)
def test_a_missing_required_tool_warns_and_skips(tmp_path, monkeypatch, capsys, tool):
    monkeypatch.setattr("dotfiles_setup.foothold.shutil.which", lambda name: None if name == tool else "/bin/x")
    run, calls = _recording_run()
    _install(tmp_path, run=run)
    assert calls == []
    assert list(tmp_path.iterdir()) == []
    assert f"{tool} not found" in capsys.readouterr().out


def test_a_failing_command_warns_without_raising(tmp_path, capsys):
    _install(tmp_path, run=_recording_run(returncode=1, stderr="no bus")[0])
    assert "no bus" in capsys.readouterr().out


def test_install_reports_success(tmp_path):
    assert _install(tmp_path) is True


def test_install_reports_failure_when_a_command_fails(tmp_path):
    assert _install(tmp_path, run=_recording_run(returncode=1)[0]) is False


def test_install_reports_failure_when_a_tool_is_missing(tmp_path, monkeypatch):
    monkeypatch.setattr("dotfiles_setup.foothold.shutil.which", lambda name: None)
    assert _install(tmp_path) is False


def test_an_unwritable_unit_dir_warns_without_raising(tmp_path, capsys):
    blocker = tmp_path / "file"
    blocker.write_text("")
    _install(blocker)
    assert "Could not set up claude-foothold.service" in capsys.readouterr().out


def test_own_tmux_uses_the_service_managers_runtime_directory_whatever_the_caller_sets(monkeypatch):
    monkeypatch.setenv("XDG_RUNTIME_DIR", "/srv/rt/1000")
    assert foothold._own_tmux("main") == ("tmux", "-S", SOCKET["main"])


def test_install_treats_a_hung_caller_lookup_as_an_unknown_session(tmp_path, monkeypatch):
    run, calls = _inside_default_server_session(monkeypatch, "work")

    def hung(argv, **kwargs):
        if tuple(argv[:2]) != ("tmux", "display-message"):
            return run(argv, **kwargs)
        assert kwargs["timeout"] == 5
        raise subprocess.TimeoutExpired(argv, 5)

    assert _install(tmp_path, run=hung) is False
    assert OLD_SESSION_END["main"] not in calls


def test_install_fails_when_the_old_session_probe_cannot_tell_whether_it_is_gone(tmp_path, capsys):
    calls = []

    def run(argv, **_):
        calls.append(tuple(argv))
        code = {OLD_SESSION_END["main"]: 1, OLD_SESSION_CHECK["main"]: 2}.get(tuple(argv), 0)
        return subprocess.CompletedProcess(argv, code, stdout="", stderr="")

    assert _install(tmp_path, run=run) is False
    assert "tmux -L default kill-session -t =claude-foothold" in capsys.readouterr().out


def test_install_fails_when_the_old_session_probe_hangs(tmp_path, capsys):
    def run(argv, **kwargs):
        if tuple(argv) == OLD_SESSION_CHECK["main"]:
            assert kwargs["timeout"] == 5
            raise subprocess.TimeoutExpired(argv, 5)
        return subprocess.CompletedProcess(argv, 1 if tuple(argv) == OLD_SESSION_END["main"] else 0, stdout="", stderr="")

    assert _install(tmp_path, run=run) is False
    out = capsys.readouterr().out
    assert "Could not check the old claude-foothold session" in out
    assert "kill-session -t =claude-foothold" in out


def test_stop_still_stops_the_units_when_the_old_session_probe_hangs(tmp_path):
    calls = []

    def run(argv, **kwargs):
        calls.append(tuple(argv))
        if tuple(argv) == OLD_SESSION_CHECK["main"]:
            raise subprocess.TimeoutExpired(argv, 5)
        return subprocess.CompletedProcess(argv, 1 if tuple(argv) == OLD_SESSION_END["main"] else 0, stdout="", stderr="")

    _installed_unit(tmp_path, "main")
    assert _act(foothold.stop_footholds, tmp_path, run=run) is False
    assert (*STOP, "claude-foothold.service") in calls


def test_restart_continues_when_the_caller_lookup_fails(tmp_path, monkeypatch, capsys):
    _installed_unit(tmp_path)
    run, _ = _inside_session(monkeypatch, "claude-foothold", "claude-foothold")

    def broken(argv, **kwargs):
        if tuple(argv[:2]) == ("tmux", "display-message"):
            raise OSError("no tmux")
        return run(argv, **kwargs)

    assert _restart(tmp_path, run=broken) is True
    assert "Could not restart" not in capsys.readouterr().out


def test_start_footholds_ends_the_old_default_server_session_after_the_start(tmp_path):
    _installed_unit(tmp_path, "main")
    run, calls = _recording_run()
    assert _act(foothold.start_footholds, tmp_path, run=run, path_entries=PATH_ENTRIES) is True
    assert calls[-2:] == [HAS_SESSION["main"], OLD_SESSION_END["main"]]


def test_start_footholds_leaves_a_unit_that_is_still_activating_alone(tmp_path):
    _installed_unit(tmp_path, "main")
    run, calls = _failing_run(HAS_SESSION["main"], IS_ACTIVE)
    _act(foothold.start_footholds, tmp_path, run=run, path_entries=PATH_ENTRIES)
    assert IS_ACTIVE in calls
    assert SESSIONLESS_STOP not in calls


def test_start_footholds_never_stops_a_unit_when_a_session_check_fails_for_another_reason(tmp_path):
    _installed_unit(tmp_path, "main")
    denied = "error connecting to /run/user/1000/claude-foothold/claude-foothold (Permission denied)"
    run, calls = _answering({HAS_SESSION["main"]: (1, denied)})
    _act(foothold.start_footholds, tmp_path, run=run, path_entries=PATH_ENTRIES)
    started = next(i for i, call in enumerate(calls) if call[: len(START)] == START)
    assert calls.index(HAS_SESSION["main"]) < started
    assert INVOCATION["main"] in calls
    assert SESSIONLESS_STOP not in calls


def _run_with_invocations(ids):
    invocations = iter(ids)
    calls = []

    def run(argv, **_):
        calls.append(tuple(argv))
        code = 1 if tuple(argv) == HAS_SESSION["main"] and SESSIONLESS_STOP not in calls else 0
        out = f"ActiveState=active\nInvocationID={next(invocations, ids[-1])}\n" if tuple(argv) == INVOCATION["main"] else ""
        return subprocess.CompletedProcess(argv, code, stdout=out, stderr=_absent_stderr(argv, code))

    return run, calls


def test_start_footholds_skips_the_stop_when_another_command_restarted_the_unit_meanwhile(tmp_path):
    _installed_unit(tmp_path, "main")
    run, calls = _run_with_invocations(["aaa", "bbb"])
    _act(foothold.start_footholds, tmp_path, run=run, path_entries=PATH_ENTRIES)
    assert calls.count(INVOCATION["main"]) == 2
    assert calls.count(HAS_SESSION["main"]) >= 3
    assert SESSIONLESS_STOP not in calls


def test_start_footholds_stops_the_unit_when_its_invocation_is_unchanged(tmp_path):
    _installed_unit(tmp_path, "main")
    run, calls = _run_with_invocations(["aaa"])
    _act(foothold.start_footholds, tmp_path, run=run, path_entries=PATH_ENTRIES)
    assert SESSIONLESS_STOP in calls


def test_start_footholds_never_stops_a_unit_whose_invocation_cannot_be_read(tmp_path):
    _installed_unit(tmp_path, "main")
    run, calls = _failing_run(HAS_SESSION["main"], INVOCATION["main"])
    _act(foothold.start_footholds, tmp_path, run=run, path_entries=PATH_ENTRIES)
    assert SESSIONLESS_STOP not in calls


def test_start_footholds_never_stops_a_unit_that_is_activating_when_its_invocation_is_read(tmp_path):
    _installed_unit(tmp_path, "main")

    def run(argv, **_):
        calls.append(tuple(argv))
        code = 1 if tuple(argv) == HAS_SESSION["main"] else 0
        out = "ActiveState=activating\nInvocationID=bbb\n" if tuple(argv) == INVOCATION["main"] else ""
        return subprocess.CompletedProcess(argv, code, stdout=out, stderr=_absent_stderr(argv, code))

    calls = []
    _act(foothold.start_footholds, tmp_path, run=run, path_entries=PATH_ENTRIES)
    assert SESSIONLESS_STOP not in calls


START_ALL = (*START, "claude-foothold.service", "claude-foothold-burst.service")
RESTART_ALL = (*RESTART[:-1], "claude-foothold.service", "claude-foothold-burst.service")


def test_start_footholds_ends_the_old_session_of_the_unit_that_started_when_another_unit_fails(tmp_path):
    _installed_unit(tmp_path, "main")
    _installed_unit(tmp_path, "burst")
    run, calls = _failing_run(START_ALL, IS_ACTIVE_BURST)
    assert _act(foothold.start_footholds, tmp_path, run=run, path_entries=PATH_ENTRIES) is False
    assert OLD_SESSION_END["main"] in calls
    assert OLD_SESSION_END["burst"] not in calls


def test_start_footholds_keeps_the_old_session_of_an_active_unit_that_has_no_session_of_its_own_when_another_unit_fails(tmp_path):
    _installed_unit(tmp_path, "main")
    _installed_unit(tmp_path, "burst")
    run, calls = _failing_run(START_ALL, HAS_SESSION["burst"])
    assert _act(foothold.start_footholds, tmp_path, run=run, path_entries=PATH_ENTRIES) is False
    assert OLD_SESSION_END["main"] in calls
    assert OLD_SESSION_END["burst"] not in calls


def test_start_footholds_still_ends_the_old_session_of_a_started_unit_when_another_units_probe_times_out(tmp_path):
    _installed_unit(tmp_path, "main")
    _installed_unit(tmp_path, "burst")
    inner, calls = _failing_run(START_ALL)

    def run(argv, **kwargs):
        if tuple(argv) == HAS_SESSION["main"] and calls.count(START_ALL) == 1 and OLD_SESSION_END["main"] not in calls:
            calls.append(tuple(argv))
            raise subprocess.TimeoutExpired(argv, 5)
        return inner(argv, **kwargs)

    assert _act(foothold.start_footholds, tmp_path, run=run, path_entries=PATH_ENTRIES) is False
    assert OLD_SESSION_END["burst"] in calls


def test_restart_footholds_ends_the_old_session_of_the_unit_that_restarted_when_another_unit_fails(tmp_path):
    _installed_unit(tmp_path, "main")
    _installed_unit(tmp_path, "burst")
    run, calls = _failing_run(RESTART_ALL, IS_ACTIVE_BURST)
    assert _act(foothold.restart_footholds, tmp_path, run=run, path_entries=PATH_ENTRIES) is False
    assert OLD_SESSION_END["main"] in calls
    assert OLD_SESSION_END["burst"] not in calls


def test_restart_footholds_ends_the_other_old_session_when_one_replacement_probe_times_out(tmp_path, capsys):
    _installed_unit(tmp_path, "main")
    _installed_unit(tmp_path, "burst")
    inner, calls = _failing_run()

    def run(argv, **kwargs):
        if tuple(argv) == HAS_SESSION["main"]:
            calls.append(tuple(argv))
            raise subprocess.TimeoutExpired(argv, 5)
        return inner(argv, **kwargs)

    assert _act(foothold.restart_footholds, tmp_path, run=run, path_entries=PATH_ENTRIES) is False
    assert OLD_SESSION_END["main"] not in calls
    assert OLD_SESSION_END["burst"] in calls
    assert "missing or unreadable" in capsys.readouterr().out


def test_restart_footholds_keeps_the_old_session_of_a_unit_whose_replacement_session_is_missing(tmp_path):
    _installed_unit(tmp_path, "main")
    _installed_unit(tmp_path, "burst")
    run, calls = _failing_run(HAS_SESSION["burst"])
    assert _act(foothold.restart_footholds, tmp_path, run=run, path_entries=PATH_ENTRIES) is False
    assert OLD_SESSION_END["main"] in calls
    assert OLD_SESSION_END["burst"] not in calls


def test_start_footholds_ends_the_old_session_of_a_unit_whose_peer_probe_times_out_after_the_start(tmp_path):
    _installed_unit(tmp_path, "main")
    _installed_unit(tmp_path, "burst")
    inner, calls = _failing_run()

    def run(argv, **kwargs):
        if tuple(argv) == HAS_SESSION["main"] and START_ALL in calls:
            calls.append(tuple(argv))
            raise subprocess.TimeoutExpired(argv, 5)
        return inner(argv, **kwargs)

    assert _act(foothold.start_footholds, tmp_path, run=run, path_entries=PATH_ENTRIES) is False
    assert OLD_SESSION_END["burst"] in calls
    assert OLD_SESSION_END["main"] not in calls


def test_retire_keeps_the_unit_file_when_the_own_server_session_cannot_be_confirmed_gone(tmp_path, capsys):
    unit = _retirable(tmp_path)
    own_kill = (*foothold._own_tmux("main"), "kill-session", "-t", "=claude-foothold")
    run, _ = _answering({own_kill: subprocess.TimeoutExpired("kill", 5), HAS_SESSION["main"]: (1, "permission denied")})
    foothold.retire_foothold(Logger(dry_run=False), "main", unit_dir=tmp_path, run=run)
    assert unit.is_file()
    assert "Keeping claude-foothold.service" in capsys.readouterr().out


def test_restart_from_main_session_still_restarts_main_when_the_old_burst_session_cannot_be_ended(
    tmp_path, monkeypatch,
):
    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/claude-foothold,123,4")
    _installed_unit(tmp_path, "main")
    _installed_unit(tmp_path, "burst")
    run, calls = _failing_run(OLD_SESSION_END["burst"])
    assert foothold.restart_footholds(
        Logger(dry_run=False), unit_dir=tmp_path, run=run, path_entries=PATH_ENTRIES,
    ) is False
    assert RESTART in calls


def test_start_leaves_the_launcher_running_when_session_checks_time_out(tmp_path):
    checks = [False, True, "timeout", "timeout", "timeout", True, False, False, False]
    result, calls = _run_start(tmp_path, ["sess", "/w", "host"], session_checks=checks)
    assert result.returncode == 0
    assert _commands_run(calls).count("has-session") == 9


def _answering(responses):
    calls = []

    def run(argv, **kwargs):
        calls.append(tuple(argv))
        answer = responses.get(tuple(argv))
        if isinstance(answer, BaseException):
            raise answer
        code, stderr = answer or (0, "")
        return subprocess.CompletedProcess(argv, code, stdout=_stdout(argv), stderr=stderr)

    return run, calls


def test_install_bounds_the_old_session_kill_and_checks_again_when_it_hangs(tmp_path):
    timeouts = []

    def run(argv, **kwargs):
        if tuple(argv) == OLD_SESSION_END["main"]:
            timeouts.append(kwargs.get("timeout"))
            raise subprocess.TimeoutExpired(argv, 5)
        stderr = "no server running" if tuple(argv) == OLD_SESSION_CHECK["main"] else ""
        return subprocess.CompletedProcess(argv, 1 if stderr else 0, stdout="", stderr=stderr)

    assert _install(tmp_path, run=run) is True
    assert timeouts == [5]


def test_install_fails_when_the_old_session_kill_hangs_and_the_check_cannot_tell(tmp_path, capsys):
    run, _ = _answering({
        OLD_SESSION_END["main"]: subprocess.TimeoutExpired("kill", 5),
        OLD_SESSION_CHECK["main"]: (1, "error connecting to /tmp/tmux-1000/default (Permission denied)"),
    })
    assert _install(tmp_path, run=run) is False
    assert "=claude-foothold" in capsys.readouterr().out


def test_install_accepts_a_missing_session_on_a_running_server_as_gone(tmp_path):
    run, _ = _answering({OLD_SESSION_END["main"]: (1, ""), OLD_SESSION_CHECK["main"]: (1, "can't find session: =claude-foothold")})
    assert _install(tmp_path, run=run) is True


def test_install_accepts_a_missing_server_socket_as_gone(tmp_path):
    message = "error connecting to /tmp/tmux-1000/default (No such file or directory)"
    run, _ = _answering({OLD_SESSION_END["main"]: (1, ""), OLD_SESSION_CHECK["main"]: (1, message)})
    assert _install(tmp_path, run=run) is True


def _retirable(tmp_path, account="main"):
    unit = tmp_path / foothold.unit_name(account)
    unit.write_text("[Service]\n")
    return unit


def test_retire_keeps_the_unit_file_and_warns_when_the_old_session_outlives_its_kill(tmp_path, capsys):
    unit = _retirable(tmp_path)
    run, _ = _failing_run(OLD_SESSION_END["main"])
    foothold.retire_foothold(Logger(dry_run=False), "main", unit_dir=tmp_path, run=run)
    assert unit.is_file()
    assert "Keeping claude-foothold.service" in capsys.readouterr().out


def test_retire_warns_and_keeps_the_unit_file_when_the_old_session_check_hangs(tmp_path, capsys):
    unit = _retirable(tmp_path)
    run, _ = _answering({
        OLD_SESSION_END["main"]: (1, ""), OLD_SESSION_CHECK["main"]: subprocess.TimeoutExpired("check", 5),
    })
    foothold.retire_foothold(Logger(dry_run=False), "main", unit_dir=tmp_path, run=run)
    assert unit.is_file()
    assert "Could not retire claude-foothold.service" in capsys.readouterr().out


def test_retire_removes_the_unit_file_when_the_old_session_is_gone(tmp_path):
    unit = _retirable(tmp_path)
    run, _ = _failing_run(OLD_SESSION_END["main"], OLD_SESSION_CHECK["main"])
    foothold.retire_foothold(Logger(dry_run=False), "main", unit_dir=tmp_path, run=run)
    assert not unit.exists()


def test_retiring_legacy_units_goes_on_after_one_whose_check_hangs(tmp_path):
    first, second = tmp_path / "claude-foothold-aaa.service", tmp_path / "claude-foothold-bbb.service"
    for unit in (first, second):
        unit.write_text("[Service]\n")
    hung = BOUNDED_OUTSIDE_SESSIONS[:-1] + ("--pipe", "--", "tmux", "-L", "default", "has-session", "-t", "=claude-foothold-aaa")

    def run(argv, **kwargs):
        if tuple(argv) == hung:
            raise subprocess.TimeoutExpired(argv, 5)
        return subprocess.CompletedProcess(argv, 1 if "kill-session" in argv and "=claude-foothold-aaa" in argv else 0, stdout="", stderr="")

    foothold.retire_legacy_footholds(Logger(dry_run=False), unit_dir=tmp_path, run=run)
    assert first.is_file()
    assert not second.exists()


def test_attach_hint_quotes_a_socket_path_with_spaces(tmp_path, monkeypatch, capsys):
    spaced = foothold._own_tmux("main", str(tmp_path / "user runtime"))
    monkeypatch.setattr(foothold, "_own_tmux", lambda account, runtime_dir=None: spaced)
    _installed_unit(tmp_path)
    run, _ = _recording_run()
    assert _restart(tmp_path, run=run) is True
    expected = f"tmux -S '{tmp_path}/user runtime/claude-foothold/claude-foothold' attach"
    assert expected in capsys.readouterr().out


def test_stop_ends_the_old_default_server_session_before_stopping_the_units(tmp_path):
    _installed_unit(tmp_path, "main")
    run, calls = _failing_run(HAS_SESSION["main"])
    assert _act(foothold.stop_footholds, tmp_path, run=run) is True
    assert calls == [OLD_SESSION_END["main"], (*STOP, "claude-foothold.service"), HAS_SESSION["main"]]


def test_stop_still_stops_the_units_when_the_old_session_cannot_be_ended_from_here(tmp_path, monkeypatch):
    _installed_unit(tmp_path, "main")
    run, calls = _inside_default_server_session(monkeypatch, "claude-foothold")
    assert _act(foothold.stop_footholds, tmp_path, run=run) is False
    assert (*STOP, "claude-foothold.service") in calls


def test_start_never_stops_a_unit_that_is_still_activating_even_when_its_session_checks_miss(tmp_path):
    _installed_unit(tmp_path, "main")
    run, calls = _failing_run(IS_ACTIVE, HAS_SESSION["main"])
    _act(foothold.start_footholds, tmp_path, run=run, path_entries=PATH_ENTRIES)
    assert calls[:2] == [RELOAD, IS_ACTIVE]
    assert SESSIONLESS_STOP not in calls


def test_restart_from_main_session_restarts_burst_before_ending_old_sessions_and_restarting_main(
    tmp_path, monkeypatch,
):
    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/claude-foothold,123,4")
    _installed_unit(tmp_path, "main")
    _installed_unit(tmp_path, "burst")
    run, calls = _recording_run()
    foothold.restart_footholds(Logger(dry_run=False), unit_dir=tmp_path, run=run, path_entries=PATH_ENTRIES)
    assert calls[-5:] == [
        (*RESTART[:-1], "claude-foothold-burst.service"), HAS_SESSION["burst"], OLD_SESSION_END["burst"],
        OLD_SESSION_END["main"], RESTART,
    ]


def test_restart_from_main_session_keeps_the_old_burst_session_when_the_burst_restart_fails(tmp_path, monkeypatch):
    monkeypatch.setenv("TMUX", "/tmp/tmux-1000/claude-foothold,123,4")
    _installed_unit(tmp_path, "main")
    _installed_unit(tmp_path, "burst")
    run, calls = _failing_run((*RESTART[:-1], "claude-foothold-burst.service"), IS_ACTIVE_BURST)
    assert foothold.restart_footholds(
        Logger(dry_run=False), unit_dir=tmp_path, run=run, path_entries=PATH_ENTRIES,
    ) is False
    assert OLD_SESSION_END["burst"] not in calls
    assert RESTART not in calls


def test_start_leaves_the_launcher_answers_alone_when_the_temp_dir_name_holds_a_dollar_sign(tmp_path):
    odd = tmp_path / "runs-$USER"
    odd.mkdir()
    result, calls = _run_start(odd, ["sess", "/w", "host"], session_checks=[False, True])
    assert result.returncode == 0
    assert _commands_run(calls).count("has-session") >= 2
