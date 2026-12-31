from datetime import UTC, datetime

import pytest
from dotfiles_setup.cli import Env, build_arg_parser, main


def test_preset_is_optional_at_parse_time():
    args = build_arg_parser().parse_args(["apply"])
    assert args.preset is None


def test_preset_accepts_any_value_at_parse_time():
    """Preset existence is validated by presets.load_preset(), not argparse —
    an unknown name here is a runtime FileNotFoundError, not a parse error."""
    parser = build_arg_parser()
    args = parser.parse_args(["apply", "--preset", "bogus"])
    assert args.preset == "bogus"


@pytest.mark.parametrize("preset", ["work", "personal", "homelab"])
def test_preset_accepts_valid_values(preset):
    parser = build_arg_parser()
    args = parser.parse_args(["apply", "--preset", preset])
    assert args.preset == preset


@pytest.mark.parametrize(("flags", "expected"), [([], False), (["--dry-run"], True)])
def test_dry_run_flag(flags, expected):
    args = build_arg_parser().parse_args(["apply", "--preset", "work", *flags])
    assert args.dry_run is expected


@pytest.mark.parametrize(
    ("flags", "expected"),
    [([], 0), (["-v"], 1), (["-vv"], 2), (["-vvv"], 3)],
)
def test_verbosity_flag(flags, expected):
    args = build_arg_parser().parse_args(["apply", "--preset", "work", *flags])
    assert args.verbosity == expected


def test_verbosity_accumulates_across_distinct_flags():
    parser = build_arg_parser()
    args = parser.parse_args(["apply", "--preset", "work", "-v", "-vv"])
    assert args.verbosity == 3


def test_main_without_command_prints_help_and_returns_1(capsys):
    assert main([]) == 1
    out = capsys.readouterr().out
    assert "usage:" in out
    assert "apply" in out


def test_top_level_help_lists_apply_subcommand_and_examples(capsys):
    parser = build_arg_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["-h"])
    out = capsys.readouterr().out
    assert "apply" in out
    assert "Examples:" in out
    assert "dfctl apply --preset work" in out


def test_apply_parses_install_flags():
    args = build_arg_parser().parse_args(["apply", "--preset", "work", "--prune"])
    assert (args.command, args.preset, args.prune) == ("apply", "work", True)


@pytest.mark.parametrize("command", ["install", "private"])
def test_the_removed_aliases_do_not_parse(command):
    parser = build_arg_parser()
    with pytest.raises(SystemExit):
        parser.parse_args([command])


def test_overlay_clone_requires_subcommand():
    parser = build_arg_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["overlay"])


def test_overlay_clone_requires_repo():
    parser = build_arg_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["overlay", "clone"])


def test_overlay_clone_dest_defaults_to_none():
    parser = build_arg_parser()
    args = parser.parse_args(["overlay", "clone", "--repo", "git@github.com:you/dotfiles-overlay.git"])
    assert args.dest is None


def test_overlay_forget_takes_dry_run_and_verbose():
    args = build_arg_parser().parse_args(["overlay", "forget", "--dry-run", "-v"])
    assert (args.overlay_command, args.dry_run, args.verbosity) == ("forget", True, 1)


def test_foothold_requires_subcommand():
    parser = build_arg_parser()
    with pytest.raises(SystemExit):
        parser.parse_args(["foothold"])


@pytest.mark.parametrize(("flags", "expected"), [
    ([], None), (["--remote-control"], True), (["--no-remote-control"], False),
])
def test_apply_takes_the_remote_control_answer(flags, expected):
    assert build_arg_parser().parse_args(["apply", *flags]).remote_control is expected


def test_apply_rejects_both_remote_control_answers():
    parser = build_arg_parser()
    with pytest.raises(SystemExit) as error:
        parser.parse_args(["apply", "--remote-control", "--no-remote-control"])
    assert error.value.code == 2


def test_env_now_iso_uses_clock():
    env = Env(clock=lambda: datetime(2030, 1, 2, tzinfo=UTC))
    assert env.now_iso() == "2030-01-02T00:00:00+00:00"


def test_each_subcommand_parser_is_built_by_its_own_function():
    parser = build_arg_parser()
    assert parser.parse_args(["apply", "-vv", "--force"]).verbosity == 2
    assert parser.parse_args(["overlay", "clone", "--repo", "x"]).overlay_command == "clone"


def test_setup_takes_no_flags():
    args = build_arg_parser().parse_args(["setup"])
    assert (args.command, args.dry_run, args.verbosity) == ("setup", False, 0)
    with pytest.raises(SystemExit) as stopped:
        main(["setup", "--preset", "work"])
    assert stopped.value.code == 2


def test_setup_without_a_terminal_exits_2(monkeypatch, tmp_path):
    monkeypatch.setattr("sys.stdin.isatty", lambda: False, raising=False)
    assert main(["setup"], Env(home=tmp_path)) == 2


@pytest.mark.parametrize(("stdin", "stdout"), [(True, True), (True, False), (False, True)])
def test_setup_needs_a_terminal_for_input_and_output(monkeypatch, tmp_path, stdin, stdout):
    seen = []
    monkeypatch.setattr("sys.stdin.isatty", lambda: stdin, raising=False)
    monkeypatch.setattr("sys.stdout.isatty", lambda: stdout, raising=False)
    monkeypatch.setattr("dotfiles_setup.cli.run_setup", lambda *_, interactive: seen.append(interactive) or 0)
    main(["setup"], Env(home=tmp_path))
    assert seen == [stdin and stdout]


def test_prune_flag_parses():
    assert build_arg_parser().parse_args(["apply", "--prune"]).prune is True
    assert build_arg_parser().parse_args(["apply"]).prune is False
