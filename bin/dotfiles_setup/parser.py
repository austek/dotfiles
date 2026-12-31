"""The dfctl argument parser."""
from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from dotfiles_setup import foothold, overlay


class _AddVerbosity(argparse.Action):
    """-v/-vv/-vvv are three distinct flag strings, each adding a fixed
    amount to a shared counter — not repetitions of one flag."""

    def __init__(self, *args, amount: int, **kwargs):
        self._amount = amount
        super().__init__(*args, **kwargs)

    def __call__(
        self,
        parser: argparse.ArgumentParser,
        namespace: argparse.Namespace,
        values: object,
        option_string: str | None = None,
    ) -> None:
        namespace.verbosity = getattr(namespace, "verbosity", 0) + self._amount


_DRY_RUN_HELP = "Show what would be done without executing commands."
_EPILOG = (
    "Examples:\n"
    "  dfctl setup  (first run on a new machine)\n"
    "  dfctl apply --preset work\n"
    "  dfctl apply  (reuses the preset saved on this machine)\n"
    "  dfctl apply --preset personal --dry-run\n"
    "  dfctl apply --preset homelab -v\n"
    "  dfctl propose  (commit local config changes and open a PR)\n"
    "  dfctl overlay clone --repo git@github.com:you/dotfiles-overlay.git\n"
)
_VERBOSITY_FLAGS = (
    (("-v", "--verbose"), 1, "Show step-by-step progress (INFO/SUCCESS messages)."),
    (("-vv",), 2, "Also show raw output from apt/stow/dpkg/etc."),
    (("-vvv",), 3, "Full debug: also enable command tracing."),
)


def _add_install_flags(install_p: argparse.ArgumentParser) -> None:
    install_p.add_argument(
        "--preset",
        help="Machine profile to set up. Overrides the preset saved on this machine; required on the first run.",
    )
    install_p.add_argument("--dry-run", action="store_true", help=_DRY_RUN_HELP)
    install_p.add_argument(
        "--reconfigure", action="store_true", help="Re-prompt for git identity even if already configured."
    )
    install_p.add_argument(
        "--force",
        action="store_true",
        help="Back up files that block stow (to ~/.local/state/dotfiles/stow-backups/<timestamp>) and stow anyway.",
    )
    install_p.add_argument(
        "--accept-drift",
        action="store_true",
        help="Overwrite ~/.claude/settings.json even if it was edited since the last install (the old file is kept as .bak-<timestamp>).",
    )
    system_g = install_p.add_mutually_exclusive_group()
    system_g.add_argument(
        "--system", dest="system", action="store_const", const="always",
        help="Always run the sudo steps (apt installs and removals, snapd, apt sources, docker group, login shell).",
    )
    system_g.add_argument(
        "--no-system", dest="system", action="store_const", const="never",
        help="Skip the sudo steps and run only the user-level ones.",
    )
    remote_g = install_p.add_mutually_exclusive_group()
    remote_g.add_argument(
        "--remote-control", dest="remote_control", action="store_const", const=True,
        help="Run a Claude Remote Control session at boot, and save that answer for this machine.",
    )
    remote_g.add_argument(
        "--no-remote-control", dest="remote_control", action="store_const", const=False,
        help="Remove the boot session, and save that answer for this machine.",
    )
    install_p.add_argument(
        "--upgrade",
        action="store_true",
        help="Also upgrade every installed apt package (dist-upgrade), Flatpak apps and installed tools (not nvm, Node or Oh My Zsh). Forces the sudo steps.",
    )
    install_p.add_argument(
        "--prune",
        action="store_true",
        help=(
            "Uninstall installed packages the repo or overlay dropped, or that you opted out of, "
            "without asking for confirmation. apt removals run only in the system stage."
        ),
    )
    install_p.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help=(
            "Apply without asking to continue after the plan is shown. Needed when there is no terminal. "
            "Does not approve removals; pass --prune for those."
        ),
    )
    install_p.set_defaults(system="auto")


def _add_verbosity_flags(parser: argparse.ArgumentParser) -> None:
    for flags, amount, help_text in _VERBOSITY_FLAGS:
        parser.add_argument(*flags, nargs=0, action=_AddVerbosity, amount=amount, help=help_text)


def _build_install_parser(sub: Any) -> None:
    command_p = sub.add_parser(
        "apply", help="make this machine match the repo: install, update and remove packages and config"
    )
    _add_install_flags(command_p)
    _add_verbosity_flags(command_p)
    command_p.set_defaults(verbosity=0)


def _build_setup_parser(sub: Any) -> None:
    summary = "answer the first-run questions, then run apply"
    setup_p = sub.add_parser("setup", help=summary, description=f"{summary[0].upper()}{summary[1:]}.")
    setup_p.set_defaults(dry_run=False, verbosity=0)


def _build_clone_parser(overlay_sub: Any) -> None:
    clone_p = overlay_sub.add_parser(
        "clone", help="git-clone your overlay repo so apply can auto-detect and layer it"
    )
    clone_p.add_argument(
        "--repo",
        required=True,
        help="Git URL of your overlay repo, e.g. git@github.com:you/dotfiles-overlay.git",
    )
    clone_p.add_argument(
        "--dest", type=Path, default=None, help=f"Clone destination (default: {overlay.DEFAULT_OVERLAY_ROOT})."
    )
    clone_p.add_argument("--dry-run", action="store_true", help=_DRY_RUN_HELP)
    clone_p.add_argument(
        "-v", "--verbose", nargs=0, action=_AddVerbosity, amount=1, help="Confirm what was cloned and where."
    )
    clone_p.set_defaults(verbosity=0)


def _build_forget_parser(overlay_sub: Any) -> None:
    forget_p = overlay_sub.add_parser(
        "forget", help="drop a deleted overlay from the saved state so apply offers removals again"
    )
    forget_p.add_argument("--dry-run", action="store_true", help=_DRY_RUN_HELP)
    forget_p.add_argument(
        "-v", "--verbose", nargs=0, action=_AddVerbosity, amount=1, help="Confirm which overlay was forgotten."
    )
    forget_p.set_defaults(verbosity=0)


def _build_overlay_parser(sub: Any) -> None:
    overlay_p = sub.add_parser(
        "overlay", help="manage the optional overlay repo (see docs/agents/presets.md)"
    )
    overlay_sub = overlay_p.add_subparsers(dest="overlay_command", metavar="overlay-command", required=True)
    _build_clone_parser(overlay_sub)
    _build_forget_parser(overlay_sub)


_FOOTHOLD_COMMANDS = (
    ("start", "start the foothold units that are not running", "started"),
    ("stop", "stop the foothold units and end their tmux sessions until the next start or boot", "stopped"),
    ("restart", "kill each foothold's tmux session and restart its systemd unit", "restarted"),
)


def _build_foothold_command_parser(foothold_sub: Any, name: str, summary: str, done: str) -> None:
    command_p = foothold_sub.add_parser(name, help=summary)
    command_p.add_argument(
        "account", nargs="?", default=foothold.ALL, choices=(foothold.ALL, foothold.ACCOUNT),
        help="the foothold to act on (default: all)",
    )
    command_p.add_argument("--dry-run", action="store_true", help=_DRY_RUN_HELP)
    command_p.add_argument(
        "-v", "--verbose", nargs=0, action=_AddVerbosity, amount=1, help=f"Confirm what was {done}."
    )
    command_p.set_defaults(verbosity=0)


def _build_foothold_parser(sub: Any) -> None:
    foothold_p = sub.add_parser(
        "foothold", help="manage this machine's Claude Remote Control session"
    )
    foothold_sub = foothold_p.add_subparsers(dest="foothold_command", metavar="foothold-command", required=True)
    for name, summary, done in _FOOTHOLD_COMMANDS:
        _build_foothold_command_parser(foothold_sub, name, summary, done)


def _build_propose_parser(sub: Any) -> None:
    summary = "commit changes to a branch, push it and open a PR (backup/<timestamp> from main); main checkout only"
    sub.add_parser("propose", help=summary, description=f"{summary[0].upper()}{summary[1:]}.")


def _build_doctor_parser(sub: Any) -> None:
    doctor_p = sub.add_parser(
        "doctor",
        help="check this machine for problems; `doctor fix` applies the fixes",
        description="Check this machine for problems. `dfctl doctor fix` reruns the checks and runs the fix commands.",
    )
    doctor_p.add_argument("names", nargs="*", metavar="check", help="Checks to run (default: all); `fix` first applies the fixes.")
    doctor_p.add_argument("--list-checks", action="store_true", help="List the checks in run order.")
    doctor_p.add_argument("--json", action="store_true", help="Print the findings as JSON.")
    doctor_p.add_argument("--dry-run", action="store_true", help="With `fix`, print the commands without running them.")
    doctor_p.add_argument("-y", "--yes", action="store_true", help="With `fix`, run the commands without asking. Needed when there is no terminal.")
    _add_verbosity_flags(doctor_p)
    doctor_p.set_defaults(verbosity=0)


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="dfctl",
        description="Bootstrap this machine from the dotfiles repo.",
        epilog=_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = parser.add_subparsers(dest="command", metavar="command")
    _build_setup_parser(sub)
    _build_install_parser(sub)
    _build_propose_parser(sub)
    _build_doctor_parser(sub)
    _build_overlay_parser(sub)
    _build_foothold_parser(sub)
    return parser
