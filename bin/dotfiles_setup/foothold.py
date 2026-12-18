"""Boot-time Claude Code Remote Control sessions, one per account, each run as a tmux-hosted systemd user unit.

The main account's session is named after the machine's hostname and the burst account's (see bin/claude-burst-link)
after the hostname plus `-burst`. Which accounts get one is the preset's `footholds` list.
"""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from collections.abc import Callable, Iterable, Iterator
from functools import partial
from pathlib import Path

from dotfiles_setup import path_dirs
from dotfiles_setup.log import Logger

UNIT_DIR = Path.home() / ".config" / "systemd" / "user"
BURST_DIR = Path.home() / ".claude-burst"
ACCOUNTS = ("main", "burst")
ALL = "all"
_OUTSIDE_SESSIONS = ("systemd-run", "--user", "--wait", "--collect", "--quiet", "--")
_CHECK_TIMEOUT_SECONDS = 5
_BOUNDED_OUTSIDE_SESSIONS = (*_OUTSIDE_SESSIONS[:-1], f"--property=RuntimeMaxSec={_CHECK_TIMEOUT_SECONDS}", "--")
_BOUNDED_OUTSIDE_SESSIONS_PIPED = (*_BOUNDED_OUTSIDE_SESSIONS[:-1], "--pipe", "--")
_NO_SUCH_SESSION = ("no server running", "can't find session", "(No such file or directory)")
REQUIRED_TOOLS = ("systemctl", "tmux", "curl")
NETWORK_PROBE_URL = "https://api.anthropic.com"
LAUNCHER = "%h/.dotfiles/bin/claude-foothold-launch"
_NOTIFY_FROM_ANY_UNIT_PROCESS = "NotifyAccess=all"
_KILL_OLD_SESSION = f"{' '.join(_OUTSIDE_SESSIONS)} tmux -L default kill-session -t ="


def session_name(account: str) -> str:
    return "claude-foothold" if account == "main" else f"claude-foothold-{account}"


def _own_tmux(account: str, runtime_dir: str | None = None) -> tuple[str, ...]:
    """Each foothold runs its own tmux server, on a socket named after its session in the user runtime directory.

    The directory is the service manager's, `/run/user/<uid>`, which the unit's `%t` and `XDG_RUNTIME_DIR` name, never
    the caller's `XDG_RUNTIME_DIR`. The path is absolute, so `TMUX_TMPDIR` in a caller's environment cannot point the
    command at another server. `runtime_dir` overrides the directory; the unit file passes `%t`.
    """
    base = runtime_dir or f"/run/user/{os.getuid()}"
    return ("tmux", "-S", f"{base}/claude-foothold/{session_name(account)}")


def unit_name(account: str) -> str:
    return f"{session_name(account)}.service"


def remote_control_name(account: str) -> str:
    """systemd expands %H to the hostname when the unit starts, so a renamed machine needs no rewrite."""
    return "%H" if account == "main" else f"%H-{account}"


def _legacy_units(unit_dir: Path) -> list[Path]:
    """Units were named after the preset (claude-foothold-<preset>.service) before they were named after the hostname."""
    current = {unit_name(account) for account in ACCOUNTS}
    return sorted(u for u in unit_dir.glob("claude-foothold-*.service") if u.name not in current)


def _launch_command(account: str) -> str:
    command = f"{LAUNCHER} --start {session_name(account)} %h/Workspace {remote_control_name(account)}"
    return command if account == "main" else f"{command} {account}"


def _service_section(account: str, path_entries: tuple[str, ...]) -> tuple[str, ...]:
    return (
        "[Service]",
        "Type=notify",
        _NOTIFY_FROM_ANY_UNIT_PROCESS,
        "KillMode=process",
        "TimeoutStartSec=300",
        "Restart=on-failure",
        "RestartSec=30",
        f'Environment="PATH={":".join(path_dirs.for_systemd(path_entries))}"',
        # The link gains carrier before DNS and routes work; Remote Control fails session creation if it starts earlier.
        f"ExecStartPre=/usr/bin/env curl -s --retry 30 --retry-delay 2 --retry-all-errors --max-time 5 -o /dev/null {NETWORK_PROBE_URL}",
        f"ExecStart={_launch_command(account)}",
        _end_session_from_systemd_on_stop(account),
    )


def _end_session_from_systemd_on_stop(account: str) -> str:
    """Ends the tmux session after a stop, a restart, a launcher exit or a start that fails before readiness.

    It never runs on a plain start. systemd runs it outside the pane, so a restart issued from inside the session
    still completes.
    """
    return f"ExecStopPost=-/usr/bin/env {' '.join(_own_tmux(account, '%t'))} kill-session -t ={session_name(account)}"


def render_unit(account: str, path_entries: tuple[str, ...]) -> str:
    unit_section = (
        "[Unit]",
        f"Description=Claude remote-control session {remote_control_name(account)}",
        "After=network-online.target",
        "Wants=network-online.target",
    )
    install_section = ("[Install]", "WantedBy=default.target")
    sections = (unit_section, _service_section(account, path_entries), install_section)
    return "\n\n".join("\n".join(section) for section in sections) + "\n"


def _has_session(account: str, run) -> bool:
    """Reports whether the account's session exists on its own tmux server; a hung server raises TimeoutExpired."""
    argv = (*_own_tmux(account), "has-session", "-t", f"={session_name(account)}")
    return run(argv, capture_output=True, stdin=subprocess.DEVNULL, timeout=_CHECK_TIMEOUT_SECONDS).returncode == 0


def _end_session_on_default_server(session: str, logger: Logger, run) -> bool:
    """Ends the named session on the tmux server whose socket is named `default`, whatever server TMUX names.

    A failed or hung kill is fine when the session is gone anyway. Returns False, with a warning, when it may still be
    there. A probe that times out raises `TimeoutExpired` instead.
    """
    if _killed_old_session(session, run) or _old_session_gone(session, run):
        return True
    logger.warn(f"The old {session} session may still be running; end it with `{_KILL_OLD_SESSION}{session}`.")
    return False


def _killed_old_session(session: str, run) -> bool:
    kill = (*_BOUNDED_OUTSIDE_SESSIONS, "tmux", "-L", "default", "kill-session", "-t", f"={session}")
    try:
        result = run(kill, capture_output=True, stdin=subprocess.DEVNULL, timeout=_CHECK_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        return False
    return result.returncode == 0


def _old_session_gone(session: str, run) -> bool:
    """Probes from a transient unit like the kill's, and returns True only when tmux says the server or session is
    missing. A probe that cannot run or times out raises instead."""
    probe = (*_BOUNDED_OUTSIDE_SESSIONS_PIPED, "tmux", "-L", "default", "has-session", "-t", f"={session}")
    return _reports_absent(run(probe, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                               timeout=_CHECK_TIMEOUT_SECONDS))


def _reports_absent(result: subprocess.CompletedProcess) -> bool:
    """A permission or connection error is not an absence: only tmux's own missing-session messages count."""
    return result.returncode == 1 and any(text in result.stderr for text in _NO_SUCH_SESSION)


def _session_absent(account: str, run) -> bool:
    """Reports the session confirmed missing: tmux says so, rather than failing on a permission or socket error."""
    argv = (*_own_tmux(account), "has-session", "-t", f"={session_name(account)}")
    result = run(argv, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=_CHECK_TIMEOUT_SECONDS)
    return _reports_absent(result)


def _session_gone(account: str, run) -> bool:
    """Reports the session missing only when three back-to-back checks all confirm it; a hung server raises."""
    return all(_session_absent(account, run) for _ in range(3))


def _callers_tmux_server() -> str:
    """Names the tmux server this process runs on, or returns an empty string outside tmux."""
    return Path(os.environ.get("TMUX", "").split(",")[0]).name


def _callers_session(run) -> str:
    """Names the tmux session this process runs in, or returns an empty string outside tmux, without a pane, or when
    the lookup fails."""
    pane = os.environ.get("TMUX_PANE", "")
    if not _callers_tmux_server() or not pane:
        return ""
    argv = ("tmux", "display-message", "-p", "-t", pane, "#{session_name}")
    try:
        result = run(argv, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=_CHECK_TIMEOUT_SECONDS)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def _may_run_this_command(session: str, run) -> bool:
    """Reports whether this process runs, or for want of an answer may run, in the named session.

    The session counts on its own tmux server or on the default one. An unknown caller session counts as a match.
    """
    return _callers_tmux_server() in (session, "default") and _callers_session(run) in (session, "")


def _end_old_session(session: str, hosts: bool, logger: Logger, run) -> bool:
    hint = f"end it afterwards with `{_KILL_OLD_SESSION}{session}`"
    if hosts:
        logger.warn(f"Deferred ending the old {session} session, which may run this command; {hint}.")
        return False
    try:
        return _end_session_on_default_server(session, logger, run)
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warn(f"Could not check the old {session} session ({exc}); {hint}.")
        return False


def _end_old_sessions(accounts: list[str], logger: Logger, run) -> bool:
    """Ends each account's session left on the default tmux server by a unit written before footholds had their own.

    Defers each session this process may run in, which ending would kill mid-run, and says how to end it afterwards.
    An unknown caller session defers all of them.
    Returns False when a session is deferred or outlives its kill; a missing old session is the usual case.
    """
    on_default = _callers_tmux_server() == "default"
    current = _callers_session(run) if on_default else None
    sessions = [session_name(account) for account in accounts]
    failed = [s for s in sessions if not _end_old_session(s, on_default and current in (s, ""), logger, run)]
    return not failed


def _write_unit(unit: Path, rendered: str) -> None:
    unit.parent.mkdir(parents=True, exist_ok=True)
    if not (unit.is_file() and unit.read_text(encoding="utf-8") == rendered):
        unit.write_text(rendered, encoding="utf-8")


def _run_command(argv: tuple[str, ...], logger: Logger, run) -> bool:
    result = run(argv, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if result.returncode != 0:
        logger.warn(f"`{' '.join(argv)}` failed: {result.stderr.strip() or result.stdout.strip()}")
    return result.returncode == 0


def _stop_sessionless(accounts: list[str], logger: Logger, run) -> bool:
    """Stops the units whose tmux session is gone, so a following start runs them instead of doing nothing.

    A unit written before it was Type=notify stays active after its session ends. A unit that is not active is
    left alone, such as one still activating, since its session may not exist yet. A unit whose session may run
    this process is deferred instead: nothing stops, the command returns False and the start never runs.
    """
    seen = _sessionless_invocations(accounts, run)
    sessionless = list(seen)
    hosts = [account for account in sessionless if _may_run_this_command(session_name(account), run)]
    if hosts:
        session = session_name(hosts[0])
        logger.warn(f"Deferred {_names(hosts)}: this command may run inside its session {session}; "
                    f"run it again from outside {session}.")
        return False
    unchanged = [account for account in sessionless if _invocation(account, run) == seen[account]]
    for account in unchanged:
        logger.say(f"Stopping {unit_name(account)}: its tmux session {session_name(account)} is gone.")
    return not unchanged or _systemctl_outside_sessions("stop", unchanged, logger, run)


def _sessionless_invocations(accounts: list[str], run) -> dict[str, str]:
    """Maps each active account whose session is gone to the unit invocation the check saw.

    A stop is skipped for a unit another command restarted since, whose new session the stop would kill.
    """
    seen = {}
    for account in accounts:
        invocation = _invocation(account, run) if _is_active(account, run) else ""
        if invocation and _session_gone(account, run):
            seen[account] = invocation
    return seen


def _invocation(account: str, run) -> str:
    """Returns the invocation ID of an active unit; an unreadable ID or a unit still starting gives an empty string."""
    argv = ("systemctl", "--user", "show", "-p", "ActiveState", "-p", "InvocationID", unit_name(account))
    result = run(argv, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    props = {key: value for key, _, value in (line.partition("=") for line in result.stdout.splitlines())}
    return props.get("InvocationID", "") if result.returncode == 0 and props.get("ActiveState") == "active" else ""


def _is_active(account: str, run) -> bool:
    argv = ("systemctl", "--user", "is-active", "--quiet", unit_name(account))
    return run(argv, capture_output=True, stdin=subprocess.DEVNULL).returncode == 0


def _sessions_exist(accounts: list[str], logger: Logger, run) -> bool:
    """Warns for each started unit whose tmux session is missing, and returns False when any is."""
    missing = [account for account in accounts if not _has_session(account, run)]
    for account in missing:
        logger.warn(f"{unit_name(account)} started but its tmux session {session_name(account)} is missing; "
                    f"see `journalctl --user -u {unit_name(account)}`.")
    return not missing


def _live_sessions(accounts: list[str], logger: Logger, run) -> list[str]:
    """Returns the accounts whose own tmux session exists, and warns for each other; a probe that times out is not live."""
    live = [account for account in accounts if _has_session_unless_timed_out(account, run)]
    for account in (a for a in accounts if a not in live):
        logger.warn(f"{unit_name(account)} started but its tmux session {session_name(account)} is missing or "
                    f"unreadable; see `journalctl --user -u {unit_name(account)}`.")
    return live


def _end_old_sessions_once_replaced(accounts: list[str], logger: Logger, run) -> bool:
    """Ends the old session of each account whose own session exists, and returns False when any account lacks one or an old session is deferred or fails to end.

    An account without a confirmed replacement keeps its old session, which may be the only one running.
    """
    live = _live_sessions(accounts, logger, run)
    return _end_old_sessions(live, logger, run) and len(live) == len(accounts)


def _missing_tools() -> tuple[str, ...]:
    return tuple(tool for tool in REQUIRED_TOOLS if shutil.which(tool) is None)


def _hosts_this_command(logger: Logger, unit: Path, session: str, run) -> bool:
    """Reports whether `session` runs this process, and then warns how to retire `unit` later."""
    if not _may_run_this_command(session, run):
        return False
    logger.warn(f"Leaving {unit.name}: this command runs inside its session {session}. End that session, "
                "then run `dfctl apply` again from outside it to retire the unit.")
    return True


def _retire_unit(logger: Logger, unit: Path, session: str, end_session: Callable[[], bool], run) -> None:
    """Leaves the unit whose session runs this process, since stopping it would kill this run before it finishes.

    Keeps the unit file while its session may still be running, so a later `dfctl apply` retries the cleanup.
    """
    if not unit.is_file() or _hosts_this_command(logger, unit, session, run):
        return
    if logger.dry_run_notice(f"Would retire {unit.name} and its tmux session."):
        return
    try:
        _run_command(("systemctl", "--user", "disable", "--now", unit.name), logger, run)
        if not end_session():
            logger.warn(f"Keeping {unit.name} so the next `dfctl apply` retries ending its session.")
            return
        unit.unlink()
        _run_command(("systemctl", "--user", "daemon-reload"), logger, run)
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warn(f"Could not retire {unit.name}: {exc}")
        return
    logger.info(f"Retired {unit.name}.")


def _end_own_session(account: str, run) -> bool:
    """Ends the session on the account's own server, and returns True when it is gone, whether or not the kill ran."""
    kill = (*_own_tmux(account), "kill-session", "-t", f"={session_name(account)}")
    try:
        if run(kill, capture_output=True, stdin=subprocess.DEVNULL, timeout=_CHECK_TIMEOUT_SECONDS).returncode == 0:
            return True
    except subprocess.TimeoutExpired:
        pass
    return _session_absent(account, run)


def retire_foothold(logger: Logger, account: str, unit_dir: Path = UNIT_DIR, run=subprocess.run) -> None:
    """Disables an account's unit, ends its tmux session on its own server and on the default server, and removes its unit file once both sessions are confirmed gone.

    No-op without that unit.
    """

    def end_session() -> bool:
        own_ended = _end_own_session(account, run)
        return _end_session_on_default_server(session_name(account), logger, run) and own_ended

    _retire_unit(logger, unit_dir / unit_name(account), session_name(account), end_session, run)


def retire_legacy_footholds(logger: Logger, unit_dir: Path = UNIT_DIR, run=subprocess.run) -> None:
    """Retires every preset-named unit an older install wrote, whichever preset it was for."""
    for unit in _legacy_units(unit_dir):
        session = unit.name.removesuffix(".service")
        end_session = partial(_end_session_on_default_server, session, logger, run)
        _retire_unit(logger, unit, session, end_session, run)


def _rewrite_if_stale(unit: Path, account: str, logger: Logger, path_entries: tuple[str, ...]) -> None:
    rendered = render_unit(account, path_entries)
    if unit.read_text(encoding="utf-8") != rendered:
        _write_unit(unit, rendered)
        logger.info(f"Rewrote stale {unit.name}.")


def _network_up(logger: Logger, run) -> bool:
    probe = ("curl", "-s", "--max-time", "5", "-o", "/dev/null", NETWORK_PROBE_URL)
    return _run_command(probe, logger, run)


def _names(accounts: list[str]) -> str:
    return ", ".join(unit_name(account) for account in accounts)


def _attach_hint(accounts: list[str]) -> str:
    return " or ".join(f"`{shlex.join((*_own_tmux(account), 'attach'))}`" for account in accounts)


def _reload(accounts: list[str], unit_dir: Path, logger: Logger, run, path_entries: tuple[str, ...]) -> bool:
    for account in accounts:
        _rewrite_if_stale(unit_dir / unit_name(account), account, logger, path_entries)
    return _run_command(("systemctl", "--user", "daemon-reload"), logger, run)


def _systemctl_outside_sessions(verb: str, accounts: list[str], logger: Logger, run) -> bool:
    """Runs `systemctl --user <verb>` on the accounts' units from a transient unit outside every foothold session.

    systemctl acts on each unit in turn, and ending a foothold session kills a caller inside it before it reaches the
    next unit. Returns the systemctl result, which `--wait` carries back.
    """
    argv = (*_OUTSIDE_SESSIONS, "systemctl", "--user", verb, *(unit_name(account) for account in accounts))
    return _run_command(argv, logger, run)


def _perform(logger: Logger, verb: str, accounts: list[str], steps: Iterable[Callable[[], bool]], done: str) -> bool:
    """Runs `steps` in order until one fails, then prints `done` when every one succeeded."""
    try:
        succeeded = all(step() for step in steps)
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warn(f"Could not {verb} {_names(accounts)}: {exc}")
        return False
    if succeeded:
        logger.say(done)
    return succeeded


def _restart_units(logger: Logger, accounts: list[str], unit_dir: Path, run, path_entries: tuple[str, ...]) -> bool:
    names = _names(accounts)
    if logger.dry_run_notice(f"Would rewrite {names} if stale, then restart them."):
        return True
    def steps() -> Iterator[Callable[[], bool]]:
        yield lambda: _network_up(logger, run)
        yield lambda: _reload(accounts, unit_dir, logger, run, path_entries)
        yield lambda: _restart_then_end_old_sessions(accounts, logger, run)

    return _perform(logger, "restart", accounts, steps(), f"Restarted {names}; attach with {_attach_hint(accounts)}.")


def _restart_then_end_old_sessions(accounts: list[str], logger: Logger, run) -> bool:
    """Ends each old session only once its restart succeeds and its replacement session is confirmed, unless that restart ends this process's own session.

    The account whose session runs this process restarts last, since nothing after its restart runs. Its old session
    ends just before, and the restart runs whatever that returns. A failed restart stops the rest after ending the old
    sessions of the units that came up; a failed old-session end makes the result False without stopping it.
    """
    host = _restarted_host(accounts, run)
    others = [account for account in accounts if session_name(account) != host]
    hosted = [account for account in accounts if session_name(account) == host]
    if others and not _systemctl_outside_sessions("restart", others, logger, run):
        _end_old_sessions_of_live(others, logger, run)
        return False
    ended = _end_old_sessions_once_replaced(others, logger, run) if others else True
    return _end_old_then_restart(hosted, host, logger, run) and ended if hosted else ended


def _has_session_unless_timed_out(account: str, run) -> bool:
    """Reports whether the session exists; a probe that times out counts as not live, so other accounts still end theirs."""
    try:
        return _has_session(account, run)
    except subprocess.TimeoutExpired:
        return False


def _end_old_sessions_of_live(accounts: list[str], logger: Logger, run) -> None:
    """After a failed multi-unit systemctl call, ends the old session of each unit that is up with its own session.

    A unit that did not come up keeps its old session, which may be the only one running.
    """
    live = [account for account in accounts if _is_active(account, run) and _has_session_unless_timed_out(account, run)]
    if live:
        _end_old_sessions(live, logger, run)


def _end_old_then_restart(accounts: list[str], host: str, logger: Logger, run) -> bool:
    logger.say(f"Restarting {_names(accounts)}: this command runs inside {host}, so the restart ends this session.")
    ended = _end_old_sessions(accounts, logger, run)
    return _systemctl_outside_sessions("restart", accounts, logger, run) and ended


def _restarted_host(accounts: list[str], run) -> str:
    """Names the restarted account's session on its own server that may run this process, or returns an empty string."""
    server = _callers_tmux_server()
    sessions = [session_name(account) for account in accounts]
    return server if server in sessions and _callers_session(run) in (server, "") else ""


def restart_foothold(
    logger: Logger, account: str, unit_dir: Path = UNIT_DIR, run=subprocess.run, *, path_entries: tuple[str, ...],
) -> bool:
    """Restarts an account's unit in a fresh tmux session. Safe to call from inside the foothold session.

    Returns False when the unit is missing or the restart fails; warns instead of raising.
    """
    unit = unit_dir / unit_name(account)
    if not unit.is_file():
        logger.warn(f"{unit.name} is not installed; run `dfctl apply` first.")
        return False
    return _restart_units(logger, [account], unit_dir, run, path_entries)


def _installed(logger: Logger, account: str, unit_dir: Path) -> list[str]:
    wanted = ACCOUNTS if account == ALL else (account,)
    installed = [name for name in wanted if (unit_dir / unit_name(name)).is_file()]
    if not installed and account == ALL:
        logger.warn("No foothold is installed; run `dfctl apply` on a preset that enables one.")
    elif not installed:
        logger.warn(f"{unit_name(account)} is not installed; run `dfctl apply` first.")
    return installed


def restart_footholds(
    logger: Logger, unit_dir: Path = UNIT_DIR, run=subprocess.run, *, path_entries: tuple[str, ...], account: str = ALL,
) -> bool:
    """Restarts the installed units `account` names (every one for `all`) together.

    Returns False when none of them is installed or the restart fails.
    """
    installed = _installed(logger, account, unit_dir)
    return bool(installed) and _restart_units(logger, installed, unit_dir, run, path_entries)


def _start_units(logger: Logger, accounts: list[str], unit_dir: Path, run, path_entries: tuple[str, ...]) -> bool:
    names = _names(accounts)
    if logger.dry_run_notice(f"Would rewrite {names} if stale, then start them."):
        return True
    steps = (
        lambda: _reload(accounts, unit_dir, logger, run, path_entries),
        lambda: _stop_sessionless(accounts, logger, run),
        lambda: _start_then_end_old_sessions(accounts, logger, run),
    )
    return _perform(logger, "start", accounts, steps, f"Started {names}; attach with {_attach_hint(accounts)}.")


def _start_then_end_old_sessions(accounts: list[str], logger: Logger, run) -> bool:
    """Starts the units, then ends the old session of each unit whose own session exists.

    After a failed start, only the units that came up with their own session lose theirs.
    """
    if _systemctl_outside_sessions("start", accounts, logger, run):
        return _end_old_sessions_once_replaced(accounts, logger, run)
    _end_old_sessions_of_live(accounts, logger, run)
    return False


def start_footholds(
    logger: Logger, unit_dir: Path = UNIT_DIR, run=subprocess.run, *, path_entries: tuple[str, ...], account: str = ALL,
) -> bool:
    """Starts the installed units `account` names (every one for `all`); a running unit keeps its session.

    Returns False when none of them is installed or the start fails.
    """
    installed = _installed(logger, account, unit_dir)
    return bool(installed) and _start_units(logger, installed, unit_dir, run, path_entries)


def _end_old_then_stop(accounts: list[str], logger: Logger, run) -> bool:
    """Ends the old default-server sessions, then stops the units, which may end the session this process runs in.

    A session left running because its end was deferred or failed makes the result False, but the units still stop.
    """
    old_sessions_ended = _end_old_sessions(accounts, logger, run)
    stopped = _systemctl_outside_sessions("stop", accounts, logger, run)
    return stopped and _own_sessions_ended(accounts, logger, run) and old_sessions_ended


def _own_sessions_ended(accounts: list[str], logger: Logger, run) -> bool:
    """Warns for each account whose own-server session is not confirmed gone, and returns False when it warns for any.

    A check that times out or cannot run raises, and `_perform` reports it.
    """
    lingering = [account for account in accounts if not _session_absent(account, run)]
    for account in lingering:
        kill = shlex.join((*_own_tmux(account), "kill-session", "-t", f"={session_name(account)}"))
        logger.warn(f"The {session_name(account)} session may still be running after the stop; end it with `{kill}`.")
    return not lingering


def _stop_units(logger: Logger, accounts: list[str], run) -> bool:
    names = _names(accounts)
    if logger.dry_run_notice(f"Would stop {names}; they stay enabled for the next boot."):
        return True
    steps = (lambda: _end_old_then_stop(accounts, logger, run),)
    done = f"Stopped {names}; `dfctl foothold start` or the next boot starts them again."
    return _perform(logger, "stop", accounts, steps, done)


def stop_footholds(logger: Logger, unit_dir: Path = UNIT_DIR, run=subprocess.run, *, account: str = ALL) -> bool:
    """Stops the installed units `account` names (every one for `all`), ending their sessions; they stay enabled.

    Returns False when none of them is installed or the stop fails.
    """
    installed = _installed(logger, account, unit_dir)
    return bool(installed) and _stop_units(logger, installed, run)


def install_foothold(
    logger: Logger, account: str, unit_dir: Path = UNIT_DIR, run=subprocess.run, burst_dir: Path = BURST_DIR,
    *, path_entries: tuple[str, ...],
) -> bool:
    """Installs and enables an account's unit and lingering. Returns whether it succeeded; warns instead of raising.

    The burst unit waits for the burst account's first login, since Remote Control cannot start without one.
    """
    unit = unit_dir / unit_name(account)
    if account == "burst" and not (burst_dir / ".credentials.json").is_file():
        logger.warn(f"Skipping {unit.name}: log in once with `cl start --burst` then /login, and re-run the install.")
        return False
    if logger.dry_run_notice(f"Would install {unit}, enable linger and start {unit.name}."):
        return True
    if missing := _missing_tools():
        logger.warn(f"{', '.join(missing)} not found; skipping {unit.name}.")
        return False
    try:
        _write_unit(unit, render_unit(account, path_entries))
        succeeded = _enable_linger_then_start(account, logger, run)
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warn(f"Could not set up {unit.name}: {exc}")
        return False
    if succeeded:
        logger.info(f"Installed {unit.name}; attach with {_attach_hint([account])}.")
    return succeeded


def _enable_linger_then_start(account: str, logger: Logger, run) -> bool:
    """Enables lingering and starts the account's unit. Returns False when any step fails, lingering included.

    Every step after lingering stops at the first failure. A failed linger does not stop them, so the unit still
    starts, but it stops at logout.
    """
    linger = _run_command(("loginctl", "enable-linger"), logger, run)
    steps = (
        partial(_run_command, ("systemctl", "--user", "daemon-reload"), logger, run),
        partial(_stop_sessionless, [account], logger, run),
        partial(_run_command, ("systemctl", "--user", "enable", unit_name(account)), logger, run),
        partial(_systemctl_outside_sessions, "start", [account], logger, run),
        partial(_sessions_exist, [account], logger, run),
        partial(_end_old_sessions, [account], logger, run),
    )
    return all(step() for step in steps) and linger


def sync_footholds(
    logger: Logger, wanted: tuple[str, ...], path_entries: tuple[str, ...],
    unit_dir: Path = UNIT_DIR, run=subprocess.run, burst_dir: Path = BURST_DIR,
) -> None:
    """Installs the wanted accounts' units and retires the rest, plus any preset-named unit an older install wrote.

    A legacy unit ran the main account, so it is retired once the main unit is up, or, for a preset without
    main, once every wanted unit is up (with none wanted, at once). Otherwise it keeps running until a later install
    finds it again by name.
    """
    for unknown in sorted(set(wanted) - set(ACCOUNTS)):
        logger.warn(f"Unknown foothold account '{unknown}'; expected one of {', '.join(ACCOUNTS)}.")
    installed: dict[str, bool] = {}
    for account in ACCOUNTS:
        if account in wanted:
            installed[account] = install_foothold(logger, account, unit_dir, run, burst_dir, path_entries=path_entries)
        else:
            retire_foothold(logger, account, unit_dir, run)
    if installed["main"] if "main" in installed else all(installed.values()):
        retire_legacy_footholds(logger, unit_dir, run)
