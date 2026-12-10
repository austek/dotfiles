from datetime import UTC, datetime

import pytest
from dotfiles_setup.cli import Env, build_arg_parser, main


def test_preset_is_optional_at_parse_time():
    args = build_arg_parser().parse_args(["install"])
    assert args.preset is None


def test_preset_accepts_any_value_at_parse_time():
    """Preset existence is validated by presets.load_preset(), not argparse —
    an unknown name here is a runtime FileNotFoundError, not a parse error."""
    parser = build_arg_parser()
    args = parser.parse_args(["install", "--preset", "bogus"])
    assert args.preset == "bogus"


@pytest.mark.parametrize("preset", ["work", "personal", "homelab"])
def test_preset_accepts_valid_values(preset):
    parser = build_arg_parser()
    args = parser.parse_args(["install", "--preset", preset])
    assert args.preset == preset


@pytest.mark.parametrize(("flags", "expected"), [([], False), (["--dry-run"], True)])
def test_dry_run_flag(flags, expected):
    args = build_arg_parser().parse_args(["install", "--preset", "work", *flags])
    assert args.dry_run is expected


@pytest.mark.parametrize(
    ("flags", "expected"),
    [([], 0), (["-v"], 1), (["-vv"], 2), (["-vvv"], 3)],
)
def test_verbosity_flag(flags, expected):
    args = build_arg_parser().parse_args(["install", "--preset", "work", *flags])
    assert args.verbosity == expected


def test_verbosity_accumulates_across_distinct_flags():
    parser = build_arg_parser()
    args = parser.parse_args(["install", "--preset", "work", "-v", "-vv"])
    assert args.verbosity == 3


def test_main_without_command_prints_help_and_returns_1(capsys):
    assert main([]) == 1
    out = capsys.readouterr().out
    assert "usage:" in out
    assert "install" in out


def test_top_level_help_lists_apply_subcommand_and_examples(capsys):
    parser = build_arg_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["-h"])
    out = capsys.readouterr().out
    assert "apply" in out
    assert "Examples:" in out
    assert "dfctl apply --preset work" in out


def test_help_hides_install_alias(capsys):
    parser = build_arg_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["-h"])
    command_lines = [line for line in capsys.readouterr().out.splitlines() if line.startswith("    ")]
    assert not any(line.split()[0] == "install" for line in command_lines if line.split())


def test_apply_parses_install_flags():
    args = build_arg_parser().parse_args(["apply", "--preset", "work", "--prune"])
    assert (args.command, args.preset, args.prune) == ("apply", "work", True)


def test_install_alias_still_parses():
    assert build_arg_parser().parse_args(["install", "--preset", "work"]).command == "install"


@pytest.mark.parametrize("command", ["overlay", "private"])
def test_overlay_clone_requires_subcommand(command):
    parser = build_arg_parser()
    with pytest.raises(SystemExit):
        parser.parse_args([command])


@pytest.mark.parametrize("command", ["overlay", "private"])
def test_overlay_clone_requires_repo(command):
    parser = build_arg_parser()
    with pytest.raises(SystemExit):
        parser.parse_args([command, "clone"])


def test_overlay_clone_dest_defaults_to_none():
    parser = build_arg_parser()
    args = parser.parse_args(["overlay", "clone", "--repo", "git@github.com:you/dotfiles-overlay.git"])
    assert args.dest is None


def test_overlay_forget_takes_dry_run_and_verbose():
    args = build_arg_parser().parse_args(["overlay", "forget", "--dry-run", "-v"])
    assert (args.overlay_command, args.dry_run, args.verbosity) == ("forget", True, 1)


def test_the_deprecated_private_command_has_no_forget():
    parser = build_arg_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["private", "forget"])


def test_the_private_command_is_hidden_from_help():
    help_text = build_arg_parser().format_help()
    assert "overlay" in help_text
    assert "private" not in help_text


def test_foothold_requires_subcommand():
    parser = build_arg_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["foothold"])


def test_env_now_iso_uses_clock():
    env = Env(clock=lambda: datetime(2030, 1, 2, tzinfo=UTC))
    assert env.now_iso() == "2030-01-02T00:00:00+00:00"


def test_each_subcommand_parser_is_built_by_its_own_function():
    parser = build_arg_parser()
    assert parser.parse_args(["install", "-vv", "--force"]).verbosity == 2
    assert parser.parse_args(["overlay", "clone", "--repo", "x"]).overlay_command == "clone"
    assert parser.parse_args(["private", "clone", "--repo", "x"]).private_command == "clone"


def test_prune_flag_parses():
    assert build_arg_parser().parse_args(["install", "--prune"]).prune is True
    assert build_arg_parser().parse_args(["install"]).prune is False
