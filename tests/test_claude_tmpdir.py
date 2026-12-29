import json
import subprocess
from pathlib import Path

from dotfiles_setup import claude_tmpdir
from dotfiles_setup.log import Logger

ROOT = Path(__file__).resolve().parent.parent
SETTINGS = {"env": {"CLAUDE_CODE_TMPDIR": "/somewhere"}}
ENABLE = ("systemctl", "--user", "enable", "systemd-tmpfiles-setup.service")


def enable(monkeypatch, settings, *, dry_run=False, returncode=0, systemctl="/usr/bin/systemctl"):
    calls = []

    def run(argv, **_):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, returncode, "", "no bus")

    monkeypatch.setattr(claude_tmpdir.shutil, "which", lambda _: systemctl)
    claude_tmpdir.enable_boot_cleanup(Logger(dry_run=dry_run), settings, run)
    return calls


def test_enables_the_unit_when_the_temp_directory_is_set(monkeypatch):
    assert enable(monkeypatch, SETTINGS) == [ENABLE]


def test_does_nothing_without_the_setting_or_systemctl_or_in_a_dry_run(monkeypatch):
    assert enable(monkeypatch, {}) == []
    assert enable(monkeypatch, SETTINGS, systemctl=None) == []
    assert enable(monkeypatch, SETTINGS, dry_run=True) == []


def test_a_failed_enable_warns(monkeypatch, capsys):
    enable(monkeypatch, SETTINGS, returncode=1)
    output = capsys.readouterr()
    assert "no bus" in output.out + output.err


def test_a_systemctl_that_cannot_run_warns(monkeypatch, capsys):
    def run(argv, **_):
        raise OSError("not executable")

    monkeypatch.setattr(claude_tmpdir.shutil, "which", lambda _: "/usr/bin/systemctl")
    claude_tmpdir.enable_boot_cleanup(Logger(dry_run=False), SETTINGS, run)
    output = capsys.readouterr()
    assert "not executable" in output.out + output.err


def test_clear_runs_the_scratchpad_hook():
    profile = json.loads((ROOT / "claude-profiles/claude_personal.json").read_text())
    commands = [
        hook["command"]
        for group in profile["hooks"]["SessionEnd"]
        if group["matcher"] == "clear"
        for hook in group["hooks"]
    ]
    assert commands == ['/usr/bin/python3 "$HOME/.claude/hooks/clear_scratchpad.py"']
    assert (ROOT / "claude/.claude/hooks/clear_scratchpad.py").is_file()


def test_the_boot_rule_covers_the_configured_directory():
    profile = json.loads((ROOT / "claude-profiles/claude_personal.json").read_text())
    rule = (ROOT / "claude/.config/user-tmpfiles.d/claude-tmp.conf").read_text().splitlines()[-1].split()
    assert rule[0] == "D!"
    assert rule[1].replace("%h", "$HOME") == profile["env"]["CLAUDE_CODE_TMPDIR"]
