"""Entry point for dfctl."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from dotfiles_setup import (
    foothold,
    overlay,
    overlay_clone,
    overlay_forget,
    path_dirs,
    state,
)
from dotfiles_setup.doctor_cmd import run_doctor, run_doctor_fix
from dotfiles_setup.env import Env
from dotfiles_setup.install_cmd import _run_install
from dotfiles_setup.log import Logger
from dotfiles_setup.parser import build_arg_parser
from dotfiles_setup.propose import run_propose
from dotfiles_setup.result import Err, Ok

__all__ = ["Env", "build_arg_parser", "main"]


def _run_overlay_clone(args: argparse.Namespace, env: Env) -> int:
    logger = Logger(dry_run=args.dry_run, verbosity=args.verbosity)
    dest = args.dest if args.dest is not None else overlay.DEFAULT_OVERLAY_ROOT
    if logger.dry_run_notice(f"Would clone {args.repo} to {dest}."):
        return 0
    result = overlay_clone.clone_overlay(args.repo, dest, run=env.run)
    if not result.succeeded:
        logger.error(result.stdout or f"git clone exited with code {result.returncode}.")
        return result.returncode
    logger.success(f"Cloned overlay to {dest}.")
    logger.success("Re-run 'dfctl apply --preset <name>' to layer it in.")
    return 0


def _run_overlay_forget(args: argparse.Namespace, env: Env) -> int:
    logger = Logger(dry_run=args.dry_run, verbosity=args.verbosity)
    path = state.state_file(env.state_dir)
    saved = state.load_state(path)
    if saved is None:
        logger.error("No preset saved on this machine; there is no overlay to forget.")
        return 2
    if saved.overlay_root is None:
        logger.success("No overlay is saved for this machine; nothing to forget.")
        return 0
    return _forget_saved(logger, saved, path, env.now_iso())


def _forget_saved(logger: Logger, saved: state.MachineState, path: Path, now: str) -> int:
    match overlay_forget.forget(saved, overlay.find_overlay_root(), now):
        case Err(error=message):
            logger.error(message)
            return 1
        case Ok(value=forgotten):
            if not logger.dry_run_notice(f"Would forget the overlay {saved.overlay_root}."):
                state.save_state(forgotten, path)
                logger.success(f"Forgot the overlay {saved.overlay_root}; the next apply offers removals again.")
            return 0


def _run_foothold(args: argparse.Namespace, env: Env) -> int:
    logger = Logger(dry_run=args.dry_run, verbosity=args.verbosity)
    saved = state.load_state(state.state_file(env.state_dir))
    if saved is None:
        logger.error("No preset saved on this machine; run 'dfctl apply --preset <name>' first.")
        return 2
    if args.foothold_command == "stop":
        return 0 if foothold.stop_footholds(logger, run=env.run, account=args.account) else 1
    match path_dirs.load(env.dotfiles_dir, overlay.find_overlay_root()):
        case Err(error=message):
            logger.error(message)
            return 2
        case Ok(value=path_entries):
            return 0 if _start_or_restart(args, env, logger, path_entries) else 1


def _start_or_restart(args: argparse.Namespace, env: Env, logger: Logger, path_entries: tuple[str, ...]) -> bool:
    action = foothold.start_footholds if args.foothold_command == "start" else foothold.restart_footholds
    return action(logger, run=env.run, path_entries=path_entries, account=args.account)


def _parse(parser: argparse.ArgumentParser, argv: list[str] | None) -> argparse.Namespace:
    args, extra = parser.parse_known_args(argv)
    if not extra:
        return args
    if args.command == "doctor" and not any(word.startswith("-") for word in extra):
        args.names = [*args.names, *extra]
        return args
    parser.error(f"unrecognized arguments: {' '.join(extra)}")


def main(argv: list[str] | None = None, env: Env | None = None) -> int:
    parser = build_arg_parser()
    args = _parse(parser, argv)
    env = env if env is not None else Env()

    if args.command is None:
        parser.print_help()
        return 1

    if args.command == "install":
        print("'dfctl install' is deprecated; use 'dfctl apply'.", file=sys.stderr)
    if args.command in ("apply", "install"):
        return _run_install(args, env)

    if args.command == "propose":
        return run_propose()

    if args.command == "doctor":
        if args.names[:1] == ["fix"]:
            return run_doctor_fix(args, env, interactive=sys.stdin.isatty())
        return run_doctor(args, env)

    if args.command == "overlay" and args.overlay_command == "clone":
        return _run_overlay_clone(args, env)

    if args.command == "overlay" and args.overlay_command == "forget":
        return _run_overlay_forget(args, env)

    if args.command == "private" and args.private_command == "clone":
        print("'dfctl private' is deprecated; use 'dfctl overlay'.", file=sys.stderr)
        return _run_overlay_clone(args, env)

    if args.command == "foothold":
        return _run_foothold(args, env)

    return 1


if __name__ == "__main__":
    sys.exit(main())
