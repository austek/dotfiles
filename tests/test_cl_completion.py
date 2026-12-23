import pytest
from _zsh_pty import OMZ_COMPLETIONS, ZSH, ZSH_COMPLETIONS
from _zsh_pty import tab as _tab

pytestmark = pytest.mark.skipif(ZSH is None, reason="zsh not installed")


def tab(tmp_path, line):
    home = tmp_path / "home"
    (home / ".ssh").mkdir(parents=True)
    (home / ".ssh" / "config").write_text("Host *\n  User me\nHost pi-box nas-box\n  HostName 10.0.0.2\n")
    (home / ".claude-work").mkdir()
    (tmp_path / "ws" / "oss" / "zsh-thing").mkdir(parents=True)
    helper = tmp_path / "stubs" / "cl-helper"
    helper.parent.mkdir()
    helper.write_text("#!/bin/sh\nprintf 'l\\tattach\\tdotfiles-work\\t/x\\ty\\n'\n")
    helper.chmod(0o755)
    env = {"WORKSPACE_ROOT": str(tmp_path / "ws"), "PATH": f"{helper.parent}:/usr/bin:/bin"}
    return _tab(home, line, ZSH_COMPLETIONS, OMZ_COMPLETIONS, env=env)


@pytest.mark.parametrize(
    ("line", "completed"),
    [
        ("cl att", "cl attach"),
        ("cl li", "cl list"),
        ("cl ne", "cl new"),
        ("cl attach dot", "cl attach dotfiles-work"),
        ("cl he", "cl help"),
        ("cl help ne", "cl help new"),
        ("cl help account cr", "cl help account create"),
        ("cl account he", "cl account help"),
        ("cl account remove work --he", "cl account remove work --help"),
        ("cl ls --he", "cl ls --help"),
        ("cl ls --pr", "cl ls --prs"),
        ("cl list --pr", "cl list --prs"),
        ("cl -H pi", "cl -H pi-box"),
        ("cl --account wo", "cl --account work"),
        ("cl account rem", "cl account remove"),
        ("cl account update wo", "cl account update work"),
        ("cl account update --he", "cl account update --help"),
        ("cl account rename --he", "cl account rename --help"),
        ("cl account remove --he", "cl account remove --help"),
    ],
)
def test_cl_completes(tmp_path, line, completed):
    out = tab(tmp_path, line)
    assert completed in out, out


def test_wildcard_hosts_are_not_offered(tmp_path):
    out = tab(tmp_path, "cl -H ")
    assert "pi-box" in out, out
    assert "nas-box" in out, out
    assert "*" not in out, out


def test_start_is_not_offered(tmp_path):
    out = tab(tmp_path, "cl ")
    words = out.split()
    assert "attach" in out, out
    assert "new" in out, out
    assert "start" not in words, out
