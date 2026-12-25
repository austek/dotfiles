import json
import os
import pty
import re
import select
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
COMPLETIONS = ROOT / "omz" / ".oh-my-zsh" / "custom" / "completions"
CL_COMPLETIONS = ROOT / "zsh" / ".config" / "zsh" / "completions"
FUNCTIONS = ROOT / "zsh" / ".config" / "zsh" / "functions"
ANSI = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]|\x1b\][^\x07]*\x07|\x07")

ZSH = shutil.which("zsh")

pytestmark = pytest.mark.skipif(ZSH is None, reason="zsh not installed")


def _drain(fd: int, quiet: float) -> str:
    chunks: list[bytes] = []
    while select.select([fd], [], [], quiet)[0]:
        data = os.read(fd, 65536)
        if not data:
            break
        chunks.append(data)
    return ANSI.sub("", b"".join(chunks).decode(errors="replace"))


def _shell(tmp_path: Path) -> tuple[subprocess.Popen, int]:
    home = tmp_path / "home"
    for account in ("work", "burst"):
        (home / f".claude-{account}").mkdir(parents=True, exist_ok=True)
    env = {"HOME": str(home), "TERM": "dumb", "PATH": f"{home / 'bin'}:/usr/bin:/bin"}
    master, slave = pty.openpty()
    proc = subprocess.Popen(
        [ZSH or "zsh", "-f"],
        stdin=slave,
        stdout=slave,
        stderr=slave,
        env=env,
        cwd=home,
        close_fds=True,
    )
    os.close(slave)
    fpath = " ".join(shlex.quote(str(path)) for path in (CL_COMPLETIONS, COMPLETIONS, FUNCTIONS))
    setup = (
        f"fpath=({fpath} $fpath); autoload -Uz compinit _claude_with_names _claude_with_extension_ids; "
        f"compinit -u -d {shlex.quote(str(tmp_path / 'zcompdump'))}; PS1='> '\n"
    )
    os.write(master, setup.encode())
    _drain(master, 2.0)
    return proc, master


def tab(tmp_path: Path, line: str) -> str:
    proc, master = _shell(tmp_path)
    try:
        os.write(master, f"{line}\t".encode())
        return _drain(master, 3.0)
    finally:
        proc.kill()
        proc.wait()
        os.close(master)


@pytest.mark.parametrize("line", ["cl new --account=", "cl new --account "])
def test_account_values_are_offered(tmp_path, line):
    out = tab(tmp_path, line)
    assert all(name in out for name in ("main", "work", "burst"))


@pytest.mark.parametrize("line", ["cl new --project oss/", "cl new --project=oss/", "cl new --account work --project oss/"])
def test_project_values_are_the_workspace_projects(tmp_path, line):
    (tmp_path / "home" / "Workspace" / "oss" / "zsh-thing").mkdir(parents=True)
    assert f"{line}zsh-thing" in tab(tmp_path, line)


def test_an_option_after_a_bare_project_completes(tmp_path):
    assert tab(tmp_path, "cl new --project --mc").endswith("cl new --project --mcps ")


def test_wrapper_values_stop_after_a_double_dash(tmp_path):
    (tmp_path / "home" / "Workspace" / "oss" / "zsh-thing").mkdir(parents=True)
    assert "zsh-thing" not in tab(tmp_path, "cl new -- --project=oss/")


def test_the_project_flag_is_offered(tmp_path):
    assert "cl new --project" in tab(tmp_path, "cl new --proj")


@pytest.mark.parametrize("line", ["cl new --plugins=", "cl new --plugins "])
def test_only_disabled_plugins_are_offered(tmp_path, line):
    claude_dir = tmp_path / "home" / ".claude"
    claude_dir.mkdir(parents=True)
    declared = {"alpha@m": False, "beta@m": False, "gamma@m": True}
    (claude_dir / "settings.json").write_text(json.dumps({"enabledPlugins": declared}))
    out = tab(tmp_path, line)
    assert "alpha" in out and "beta" in out and "gamma" not in out


@pytest.mark.parametrize("line", ["cl new --skills=", "cl new --skills ", "cl new --skills=alpha,"])
def test_only_skills_that_are_off_and_not_yet_given_are_offered(tmp_path, line):
    claude_dir = tmp_path / "home" / ".claude"
    claude_dir.mkdir(parents=True)
    overrides = {"p:beta": "off", "alpha": "off", "gamma": "on"}
    (claude_dir / "settings.json").write_text(json.dumps({"skillOverrides": overrides}))
    out = tab(tmp_path, line)
    assert "beta" in out and "gamma" not in out
    if line.endswith(","):
        assert out.rstrip().endswith(f"{line}beta")


def test_a_synced_copy_leaves_the_bare_name_to_the_other_plugin(tmp_path):
    claude_dir = tmp_path / "home" / ".claude"
    claude_dir.mkdir(parents=True)
    declared = {"twin@one": False, "twin@synced": False}
    (claude_dir / "settings.json").write_text(json.dumps({"enabledPlugins": declared}))
    assert tab(tmp_path, "cl new --plugins=twin,").rstrip().endswith("twin,twin@synced")


@pytest.mark.parametrize(
    ("settings", "line", "completed"),
    [
        ({"enabledPlugins": {"twin@one": False, "twin@synced": False}}, "cl new --plugins=twin@synced,", "twin"),
        ({"skillOverrides": {"alpha": "off", "p:alpha": "off"}}, "cl new --skills=p:alpha,", "alpha"),
    ],
)
def test_giving_one_entry_still_offers_another_that_shares_its_name(tmp_path, settings, line, completed):
    claude_dir = tmp_path / "home" / ".claude"
    claude_dir.mkdir(parents=True)
    (claude_dir / "settings.json").write_text(json.dumps(settings))
    assert tab(tmp_path, line).rstrip().endswith(f"{line}{completed}")


def _disabled_plugins(tmp_path, *names):
    claude_dir = tmp_path / "home" / ".claude"
    claude_dir.mkdir(parents=True)
    declared = {f"{name}@m": False for name in names}
    (claude_dir / "settings.json").write_text(json.dumps({"enabledPlugins": declared}))


@pytest.mark.parametrize(
    "line",
    [
        "cl new --plugins=alpha,",
        "cl new --plugins alpha,",
        "cl new --plugins alpha --plugins ",
        "cl new --plugins=alpha --plugins=",
        "cl new --plugins= alpha,",
        "cl new --plugins alpha@m,",
    ],
)
def test_a_plugin_already_given_is_not_offered_again(tmp_path, line):
    _disabled_plugins(tmp_path, "alpha", "beta")
    assert tab(tmp_path, line).rstrip().endswith(f"{line}beta")


@pytest.mark.parametrize(
    "line",
    [
        "cl new --mcps=sonarqube,coralogix,idea,vmware,",
        "cl new --mcps sonarqube,idea,vmware --mcps=coralogix,",
        "cl new --mcps= sonarqube,coralogix,idea,vmware,",
    ],
)
def test_an_mcp_entry_already_given_is_not_offered_again(tmp_path, line):
    assert tab(tmp_path, line).rstrip().endswith(f"{line}gdrive")


def test_an_mcp_entry_given_with_underscores_is_not_offered_again(tmp_path):
    extensions = tmp_path / "home" / ".config" / "zsh" / "claude-with.d"
    extensions.mkdir(parents=True)
    (extensions / "ext.zsh").write_text("restore_argv_my_tool=(true)\n")
    line = "cl new --mcps=my_tool,sonarqube,coralogix,idea,vmware,"
    out = tab(tmp_path, line)
    assert out.rstrip().endswith(f"{line}gdrive"), out


def test_a_name_shared_by_two_marketplaces_is_offered_in_full(tmp_path):
    claude_dir = tmp_path / "home" / ".claude"
    claude_dir.mkdir(parents=True)
    declared = {"twin@one": False, "twin@two": True}
    (claude_dir / "settings.json").write_text(json.dumps({"enabledPlugins": declared}))
    assert "twin@one" in tab(tmp_path, "cl new --plugins=")


@pytest.mark.parametrize("line", ["cl new --mcps=", "cl new --mcps "])
def test_with_names_are_offered(tmp_path, line):
    out = tab(tmp_path, line)
    assert all(name in out for name in ("sonarqube", "coralogix", "gdrive"))


def test_with_continues_after_a_comma(tmp_path):
    assert "coralogix" in tab(tmp_path, "cl new --mcps=sonarqube,")


@pytest.mark.parametrize(
    ("prefix", "completed"),
    [("--acc", "--account "), ("--mc", "--mcps ")],
)
def test_wrapper_flag_names_complete(tmp_path, prefix, completed):
    assert tab(tmp_path, f"cl new {prefix}").endswith(f"cl new {completed}")


@pytest.mark.parametrize(
    ("line", "completed"),
    [
        ("cl new --account work --mc", "cl new --account work --mcps "),
        ("cl --account work new --mc", "cl --account work new --mcps "),
        ("cl --account=work new --mc", "cl --account=work new --mcps "),
    ],
)
def test_flags_after_an_account_flag_still_complete(tmp_path, line, completed):
    assert tab(tmp_path, line).endswith(completed)


def test_mcp_names_follow_an_account_flag(tmp_path):
    assert "sonarqube" in tab(tmp_path, "cl new --account work --mcps=")


def test_account_names_follow_an_equals_sign_that_has_a_space_after_it(tmp_path):
    out = tab(tmp_path, "cl new --account= ")
    assert all(name in out for name in ("main", "work", "burst"))


def test_account_value_does_not_fall_back_to_files(tmp_path):
    (tmp_path / "home" / "pyproject.toml").parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / "home" / "pyproject.toml").write_text("")
    assert "pyproject.toml" not in tab(tmp_path, "cl new --account=")


@pytest.mark.parametrize(
    ("line", "description"),
    [
        ("cl ", "open a new Claude Code session"),
        ("cl help ", "manage Claude accounts"),
        ("cl account ", "delete an account and its login"),
        ("cl help account ", "delete an account and its login"),
        ("cl account help ", "delete an account and its login"),
        ("cl account update work --", "add an OTel label"),
        ("cl account remove work --", "delete without asking"),
        ("cl account update work --telemetry o", "stop OTel metrics"),
        ("cl ls --", "add the pull requests that need you"),
        ("cl new --", "enable skills for this session"),
    ],
)
def test_candidates_have_descriptions(tmp_path, line, description):
    assert description in tab(tmp_path, line)


def _fake_claude_help(tmp_path, *option_lines):
    claude = tmp_path / "home" / "bin" / "claude"
    claude.parent.mkdir(parents=True)
    lines = " ".join(shlex.quote(line) for line in ("Options:", *option_lines, "Commands:", "  mcp  Servers"))
    claude.write_text(f"#!/bin/sh\nprintf '%s\\n' {lines}\n")
    claude.chmod(0o755)


def test_cl_options_come_first_and_claude_descriptions_are_unwrapped(tmp_path):
    _fake_claude_help(
        tmp_path, "  -p, --print  Print the", "      response and exit",
        "  --allowedTools, --allowed-tools <tools...>", "      Tools to allow",
    )
    out = tab(tmp_path, "cl new --")
    assert out.index(" CL OPTIONS ") < out.index(" CLAUDE OPTIONS ")
    assert "Print the response and exit" in out
    assert "--allowed-tools" in out
    assert "--allowedTools" not in out
    assert "Servers" not in out


@pytest.mark.parametrize("given", ["--model opus", "--model=opus"])
def test_a_claude_option_already_given_is_not_offered_again(tmp_path, given):
    _fake_claude_help(tmp_path, "  --model <model>  Model to use", "  --verbose  Say more")
    out = tab(tmp_path, f"cl new {given} --")
    assert "Say more" in out
    assert "Model to use" not in out


def test_both_option_groups_align_their_descriptions(tmp_path):
    _fake_claude_help(tmp_path, "  --append-system-prompt <text>  Add to the prompt")
    out = tab(tmp_path, "cl new --")
    rows = [line for line in out.splitlines() if line.startswith("--") and " -- " in line]
    assert len(rows) == 6
    assert len({line.index(" -- ") for line in rows}) == 1


def test_a_long_description_is_cut_to_the_terminal_width(tmp_path):
    _fake_claude_help(tmp_path, f"  --verbose  Say more {'x' * 100} tail")
    out = tab(tmp_path, "cl new --")
    assert "Say more" in out
    assert "tail" not in out


def test_claude_help_runs_once_when_it_lists_no_options(tmp_path):
    claude = tmp_path / "home" / "bin" / "claude"
    claude.parent.mkdir(parents=True)
    claude.write_text('#!/bin/sh\necho call >> "$HOME/help.log"\n')
    claude.chmod(0o755)
    tab(tmp_path, "cl new --")
    assert (tmp_path / "home" / "help.log").read_text().splitlines() == ["call"]


def test_an_option_value_after_an_equals_sign_offers_no_option_names(tmp_path):
    _fake_claude_help(tmp_path, "  --model <model>  Model to use")
    assert "CL OPTIONS" not in tab(tmp_path, "cl new --model=")
