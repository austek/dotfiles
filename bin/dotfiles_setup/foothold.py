"""The boot-time Claude Code Remote Control session, run as a tmux-hosted systemd user unit.

The Remote Control session is named after the machine's hostname; the tmux session is `claude-foothold`.
A machine gets it with `dfctl apply --remote-control`; `wants_remote_control` decides when the flag is absent.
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
ACCOUNT = "main"
ALL = "all"
SESSION = "claude-foothold"
UNIT = f"{SESSION}.service"
_SYSTEMD_HOSTNAME_AT_EACH_UNIT_START = "%H"
REMOTE_CONTROL_NAME = _SYSTEMD_HOSTNAME_AT_EACH_UNIT_START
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


def _own_tmux(session: str = SESSION, runtime_dir: str | None = None) -> tuple[str, ...]:
    """The foothold runs its own tmux server, on a socket named after its session in the user runtime directory.

    The directory is the service manager's, `/run/user/<uid>`, which the unit's `%t` and `XDG_RUNTIME_DIR` name, never
    the caller's `XDG_RUNTIME_DIR`. The path is absolute, so `TMUX_TMPDIR` in a caller's environment cannot point the
    command at another server. `runtime_dir` overrides the directory; the unit file passes `%t`.
    """
    base = runtime_dir or f"/run/user/{os.getuid()}"
    return ("tmux", "-S", f"{base}/claude-foothold/{session}")


def _legacy_units(unit_dir: Path) -> list[Path]:
    """Every claude-foothold-*.service, all treated as older installs' units; the hyphen excludes the current one."""
    return sorted(unit_dir.glob("claude-foothold-*.service"))


def is_installed(unit_dir: Path = UNIT_DIR) -> bool:
    """Whether this machine has the unit, or one an older install wrote."""
    return (unit_dir / UNIT).is_file() or bool(_legacy_units(unit_dir))


def wants_remote_control(flag: bool | None, saved: object, installed: bool) -> bool:
    """The flag, else the saved answer, else whether a session is installed; a saved non-bool is no answer."""
    if flag is not None:
        return flag
    return saved if isinstance(saved, bool) else installed


def _launch_command() -> str:
    return f"{LAUNCHER} --start {SESSION} %h/Workspace {REMOTE_CONTROL_NAME}"


def _service_section(path_entries: tuple[str, ...]) -> tuple[str, ...]:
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
        f"ExecStart={_launch_command()}",
        _end_session_from_systemd_on_stop(),
    )


def _end_session_from_systemd_on_stop() -> str:
    """Ends the tmux session after a stop, a restart, a launcher exit or a start that fails before readiness.

    It never runs on a plain start. systemd runs it outside the pane, so a restart issued from inside the session
    still completes.
    """
    return f"ExecStopPost=-/usr/bin/env {' '.join(_own_tmux(SESSION, '%t'))} kill-session -t ={SESSION}"


def render_unit(path_entries: tuple[str, ...]) -> str:
    unit_section = (
        "[Unit]",
        f"Description=Claude remote-control session {REMOTE_CONTROL_NAME}",
        "After=network-online.target",
        "Wants=network-online.target",
    )
    install_section = ("[Install]", "WantedBy=default.target")
    sections = (unit_section, _service_section(path_entries), install_section)
    return "\n\n".join("\n".join(section) for section in sections) + "\n"


def _has_session(run) -> bool:
    """Reports whether the session exists on its own tmux server; a hung server raises TimeoutExpired."""
    argv = (*_own_tmux(), "has-session", "-t", f"={SESSION}")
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


def _session_absent(session: str, run) -> bool:
    """Reports the session confirmed missing: tmux says so, rather than failing on a permission or socket error."""
    argv = (*_own_tmux(session), "has-session", "-t", f"={session}")
    result = run(argv, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=_CHECK_TIMEOUT_SECONDS)
    return _reports_absent(result)


def _session_gone(run) -> bool:
    """Reports the session missing only when three back-to-back checks all confirm it; a hung server raises."""
    return all(_session_absent(SESSION, run) for _ in range(3))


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


def _end_old_session(logger: Logger, run) -> bool:
    """Ends the session left on the default tmux server by a unit written before the foothold had its own.

    Defers it when this process may run in it, which ending would kill mid-run, and says how to end it afterwards.
    Returns False when the session is deferred or outlives its kill; a missing old session is the usual case.
    """
    hint = f"end it afterwards with `{_KILL_OLD_SESSION}{SESSION}`"
    if _callers_tmux_server() == "default" and _callers_session(run) in (SESSION, ""):
        logger.warn(f"Deferred ending the old {SESSION} session, which may run this command; {hint}.")
        return False
    try:
        return _end_session_on_default_server(SESSION, logger, run)
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warn(f"Could not check the old {SESSION} session ({exc}); {hint}.")
        return False


def _write_unit(unit: Path, rendered: str) -> None:
    unit.parent.mkdir(parents=True, exist_ok=True)
    if not (unit.is_file() and unit.read_text(encoding="utf-8") == rendered):
        unit.write_text(rendered, encoding="utf-8")


def _run_command(argv: tuple[str, ...], logger: Logger, run) -> bool:
    result = run(argv, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if result.returncode != 0:
        logger.warn(f"`{' '.join(argv)}` failed: {result.stderr.strip() or result.stdout.strip()}")
    return result.returncode == 0


def _stop_sessionless(logger: Logger, run) -> bool:
    """Stops the unit when its tmux session is gone, so a following start runs it instead of doing nothing.

    A unit written before it was Type=notify stays active after its session ends. A unit that is not active is
    left alone, such as one still activating, since its session may not exist yet. When the session may run this
    process the stop is deferred instead: the command returns False and the start never runs.
    """
    seen = _sessionless_invocation(run)
    if not seen:
        return True
    if _may_run_this_command(SESSION, run):
        logger.warn(f"Deferred {UNIT}: this command may run inside its session {SESSION}; "
                    f"run it again from outside {SESSION}.")
        return False
    if _invocation(run) != seen:
        return True
    logger.say(f"Stopping {UNIT}: its tmux session {SESSION} is gone.")
    return _systemctl_outside_sessions("stop", logger, run)


def _sessionless_invocation(run) -> str:
    """Returns the unit invocation seen while the active unit's session was gone, or an empty string.

    A stop is skipped for a unit another command restarted since, whose new session the stop would kill.
    """
    invocation = _invocation(run) if _is_active(run) else ""
    return invocation if invocation and _session_gone(run) else ""


def _invocation(run) -> str:
    """Returns the invocation ID of the active unit; an unreadable ID or a unit still starting gives an empty string."""
    argv = ("systemctl", "--user", "show", "-p", "ActiveState", "-p", "InvocationID", UNIT)
    result = run(argv, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    props = {key: value for key, _, value in (line.partition("=") for line in result.stdout.splitlines())}
    return props.get("InvocationID", "") if result.returncode == 0 and props.get("ActiveState") == "active" else ""


def _is_active(run) -> bool:
    argv = ("systemctl", "--user", "is-active", "--quiet", UNIT)
    return run(argv, capture_output=True, stdin=subprocess.DEVNULL).returncode == 0


def _session_exists(logger: Logger, run) -> bool:
    """Warns when the started unit's tmux session is missing, and returns whether it exists."""
    exists = _has_session(run)
    if not exists:
        logger.warn(f"{UNIT} started but its tmux session {SESSION} is missing; see `journalctl --user -u {UNIT}`.")
    return exists


def _has_session_unless_timed_out(run) -> bool:
    """Reports whether the session exists; a probe that times out counts as not live."""
    try:
        return _has_session(run)
    except subprocess.TimeoutExpired:
        return False


def _end_old_session_once_replaced(logger: Logger, run) -> bool:
    """Ends the old session only when the new one exists, since the old one may be the only one running.

    Returns False when the new session is missing, or the old one is deferred or fails to end.
    """
    if not _has_session_unless_timed_out(run):
        logger.warn(f"{UNIT} started but its tmux session {SESSION} is missing or unreadable; "
                    f"see `journalctl --user -u {UNIT}`.")
        return False
    return _end_old_session(logger, run)


def _end_old_session_if_live(logger: Logger, run) -> None:
    """After a failed systemctl call, ends the old session only when the unit is up with its own session."""
    if _is_active(run) and _has_session_unless_timed_out(run):
        _end_old_session(logger, run)


def _missing_tools() -> tuple[str, ...]:
    return tuple(tool for tool in REQUIRED_TOOLS if shutil.which(tool) is None)


def _hosts_this_command(logger: Logger, unit: Path, session: str, run) -> bool:
    """Reports whether `session` runs this process, and then warns how to retire `unit` later."""
    if not _may_run_this_command(session, run):
        return False
    logger.warn(f"Leaving {unit.name}: this command runs inside its session {session}. End that session, "
                "then run `dfctl apply` again from outside it to retire the unit.")
    return True


def _retire_unit(logger: Logger, unit: Path, run) -> None:
    """Disables the unit, ends its session on its own and the default tmux server, and removes the unit file.

    Leaves the unit whose session runs this process, since stopping it would kill this run before it finishes.
    Tries to end both sessions even when the disable fails. Keeps the unit file when the disable fails or either
    session may still be running, so a later `dfctl apply` retries the cleanup.
    """
    session = unit.name.removesuffix(".service")
    if not unit.is_file() or _hosts_this_command(logger, unit, session, run):
        return
    if logger.dry_run_notice(f"Would retire {unit.name} and its tmux session."):
        return
    try:
        disabled = _run_command(("systemctl", "--user", "disable", "--now", unit.name), logger, run)
        ended = _end_sessions(session, logger, run)
        if not (disabled and ended):
            logger.warn(f"Keeping {unit.name} so the next `dfctl apply` retries the cleanup.")
            return
        unit.unlink()
        _run_command(("systemctl", "--user", "daemon-reload"), logger, run)
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warn(f"Could not retire {unit.name}: {exc}")
        return
    logger.info(f"Retired {unit.name}.")


def _end_sessions(session: str, logger: Logger, run) -> bool:
    own_ended = _end_own_session(session, run)
    return _end_session_on_default_server(session, logger, run) and own_ended


def _end_own_session(session: str, run) -> bool:
    """Ends the session on its own server, and returns True when it is gone, whether or not the kill ran."""
    kill = (*_own_tmux(session), "kill-session", "-t", f"={session}")
    try:
        if run(kill, capture_output=True, stdin=subprocess.DEVNULL, timeout=_CHECK_TIMEOUT_SECONDS).returncode == 0:
            return True
    except subprocess.TimeoutExpired:
        pass
    return _session_absent(session, run)


def retire_foothold(logger: Logger, unit_dir: Path = UNIT_DIR, run=subprocess.run) -> None:
    """Disables the unit, ends its tmux session and removes its unit file once the session is confirmed gone.

    No-op without the unit.
    """
    _retire_unit(logger, unit_dir / UNIT, run)


def retire_legacy_footholds(logger: Logger, unit_dir: Path = UNIT_DIR, run=subprocess.run) -> None:
    """Retires every `claude-foothold-*` unit an older install wrote."""
    for unit in _legacy_units(unit_dir):
        _retire_unit(logger, unit, run)


def _rewrite_if_stale(unit: Path, logger: Logger, path_entries: tuple[str, ...]) -> None:
    rendered = render_unit(path_entries)
    if unit.read_text(encoding="utf-8") != rendered:
        _write_unit(unit, rendered)
        logger.info(f"Rewrote stale {unit.name}.")


def _network_up(logger: Logger, run) -> bool:
    probe = ("curl", "-s", "--max-time", "5", "-o", "/dev/null", NETWORK_PROBE_URL)
    return _run_command(probe, logger, run)


def _attach_hint() -> str:
    return f"`{shlex.join((*_own_tmux(), 'attach'))}`"


def _reload(unit_dir: Path, logger: Logger, run, path_entries: tuple[str, ...]) -> bool:
    _rewrite_if_stale(unit_dir / UNIT, logger, path_entries)
    return _run_command(("systemctl", "--user", "daemon-reload"), logger, run)


def _systemctl_outside_sessions(verb: str, logger: Logger, run) -> bool:
    """Runs `systemctl --user <verb>` on the unit from a transient unit outside the foothold session.

    Ending the session kills a caller inside it. Returns the systemctl result, which `--wait` carries back.
    """
    return _run_command((*_OUTSIDE_SESSIONS, "systemctl", "--user", verb, UNIT), logger, run)


def _perform(logger: Logger, verb: str, steps: Iterable[Callable[[], bool]], done: str) -> bool:
    """Runs `steps` in order until one fails, then prints `done` when every one succeeded."""
    try:
        succeeded = all(step() for step in steps)
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warn(f"Could not {verb} {UNIT}: {exc}")
        return False
    if succeeded:
        logger.say(done)
    return succeeded


def _restart_then_end_old_session(logger: Logger, run) -> bool:
    """Restarts the unit and ends the old default-server session.

    The old session ends only after the replacement is confirmed, except when this process runs in a session named
    after the foothold: nothing after the restart would run, so the old session ends first.
    """
    if _callers_tmux_server() == SESSION and _callers_session(run) in (SESSION, ""):
        return _end_old_then_restart(logger, run)
    if not _systemctl_outside_sessions("restart", logger, run):
        _end_old_session_if_live(logger, run)
        return False
    return _end_old_session_once_replaced(logger, run)


def _end_old_then_restart(logger: Logger, run) -> bool:
    logger.say(f"Restarting {UNIT}: this command runs inside {SESSION}, so the restart ends this session.")
    ended = _end_old_session(logger, run)
    return _systemctl_outside_sessions("restart", logger, run) and ended


def _installed(logger: Logger, unit_dir: Path) -> bool:
    installed = (unit_dir / UNIT).is_file()
    if not installed:
        logger.warn("No foothold is installed; run `dfctl apply --remote-control`.")
    return installed


def restart_footholds(
    logger: Logger, unit_dir: Path = UNIT_DIR, run=subprocess.run, *, path_entries: tuple[str, ...],
) -> bool:
    """Restarts the installed unit in a fresh tmux session. Safe to call from inside the foothold session.

    Returns False when the unit is missing or the restart fails; warns instead of raising.
    """
    if not _installed(logger, unit_dir):
        return False
    if logger.dry_run_notice(f"Would rewrite {UNIT} if stale, then restart it."):
        return True

    def steps() -> Iterator[Callable[[], bool]]:
        yield lambda: _network_up(logger, run)
        yield lambda: _reload(unit_dir, logger, run, path_entries)
        yield lambda: _restart_then_end_old_session(logger, run)

    return _perform(logger, "restart", steps(), f"Restarted {UNIT}; attach with {_attach_hint()}.")


def _start_then_end_old_session(logger: Logger, run) -> bool:
    """Starts the unit, then ends the old session once the new one exists."""
    if _systemctl_outside_sessions("start", logger, run):
        return _end_old_session_once_replaced(logger, run)
    _end_old_session_if_live(logger, run)
    return False


def start_footholds(
    logger: Logger, unit_dir: Path = UNIT_DIR, run=subprocess.run, *, path_entries: tuple[str, ...],
) -> bool:
    """Starts the installed unit; a running unit keeps its session.

    Returns False when the unit is missing or the start fails.
    """
    if not _installed(logger, unit_dir):
        return False
    if logger.dry_run_notice(f"Would rewrite {UNIT} if stale, then start it."):
        return True
    steps = (
        lambda: _reload(unit_dir, logger, run, path_entries),
        lambda: _stop_sessionless(logger, run),
        lambda: _start_then_end_old_session(logger, run),
    )
    return _perform(logger, "start", steps, f"Started {UNIT}; attach with {_attach_hint()}.")


def _end_old_then_stop(logger: Logger, run) -> bool:
    """Ends the old default-server session, then stops the unit, which may end the session this process runs in.

    A session left running because its end was deferred or failed makes the result False, but the unit still stops.
    """
    old_session_ended = _end_old_session(logger, run)
    stopped = _systemctl_outside_sessions("stop", logger, run)
    return stopped and _own_session_ended(logger, run) and old_session_ended


def _own_session_ended(logger: Logger, run) -> bool:
    """Warns and returns False when the own-server session is not confirmed gone.

    A check that times out or cannot run raises, and `_perform` reports it.
    """
    ended = _session_absent(SESSION, run)
    if not ended:
        kill = shlex.join((*_own_tmux(), "kill-session", "-t", f"={SESSION}"))
        logger.warn(f"The {SESSION} session may still be running after the stop; end it with `{kill}`.")
    return ended


def stop_footholds(logger: Logger, unit_dir: Path = UNIT_DIR, run=subprocess.run) -> bool:
    """Stops the installed unit, ending its session; it stays enabled.

    Returns False when the unit is missing or the stop fails.
    """
    if not _installed(logger, unit_dir):
        return False
    if logger.dry_run_notice(f"Would stop {UNIT}; it stays enabled for the next boot."):
        return True
    done = f"Stopped {UNIT}; `dfctl foothold start` or the next boot starts it again."
    return _perform(logger, "stop", (lambda: _end_old_then_stop(logger, run),), done)


def install_foothold(
    logger: Logger, unit_dir: Path = UNIT_DIR, run=subprocess.run, *, path_entries: tuple[str, ...],
) -> bool:
    """Installs and enables the unit and lingering. Returns whether it succeeded; warns instead of raising."""
    unit = unit_dir / UNIT
    if logger.dry_run_notice(f"Would install {unit}, enable linger and start {unit.name}."):
        return True
    if missing := _missing_tools():
        logger.warn(f"{', '.join(missing)} not found; skipping {unit.name}.")
        return False
    try:
        _write_unit(unit, render_unit(path_entries))
        succeeded = _enable_linger_then_start(logger, run)
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.warn(f"Could not set up {unit.name}: {exc}")
        return False
    if succeeded:
        logger.info(f"Installed {unit.name}; attach with {_attach_hint()}.")
    return succeeded


def _enable_linger_then_start(logger: Logger, run) -> bool:
    """Enables lingering and starts the unit. Returns False when any step fails, lingering included.

    Every step after lingering stops at the first failure. A failed linger does not stop them, so the unit still
    starts, but it stops at logout.
    """
    linger = _run_command(("loginctl", "enable-linger"), logger, run)
    steps = (
        partial(_run_command, ("systemctl", "--user", "daemon-reload"), logger, run),
        partial(_stop_sessionless, logger, run),
        partial(_run_command, ("systemctl", "--user", "enable", UNIT), logger, run),
        partial(_systemctl_outside_sessions, "start", logger, run),
        partial(_session_exists, logger, run),
        partial(_end_old_session, logger, run),
    )
    return all(step() for step in steps) and linger


def sync_footholds(
    logger: Logger, wanted: bool, path_entries: tuple[str, ...],
    unit_dir: Path = UNIT_DIR, run=subprocess.run,
) -> None:
    """Installs the unit when `wanted`, and retires it otherwise.

    Units an older install wrote under other names are retired once the wanted unit is up, or at once when none is
    wanted. When the install fails they keep running, with a warning, until a later install succeeds.
    """
    if not wanted:
        retire_foothold(logger, unit_dir, run)
    elif not install_foothold(logger, unit_dir, run, path_entries=path_entries):
        for unit in _legacy_units(unit_dir):
            logger.warn(f"Keeping {unit.name} until {UNIT} installs; run `dfctl apply` again. "
                        f"If it keeps failing, stop it with `systemctl --user disable --now {unit.name}`.")
        return
    retire_legacy_footholds(logger, unit_dir, run)
