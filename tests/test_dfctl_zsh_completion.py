import pytest
from _zsh_pty import ZSH, ZSH_COMPLETIONS
from _zsh_pty import tab as _tab

pytestmark = pytest.mark.skipif(ZSH is None, reason="zsh not installed")


def tab(tmp_path, line):
    return _tab(tmp_path / "home", line, ZSH_COMPLETIONS)


@pytest.mark.parametrize(
    ("line", "options"),
    [
        ("dfctl overlay forget --", ("--dry-run", "--verbose", "--help")),
        ("dfctl overlay clone --", ("--repo", "--dest", "--dry-run")),
        ("dfctl foothold stop --", ("--dry-run", "--verbose", "--help")),
    ],
)
def test_subcommand_options_are_offered(tmp_path, line, options):
    out = tab(tmp_path, line)
    assert all(option in out for option in options), out


@pytest.mark.parametrize("action", ["start", "stop", "restart"])
def test_foothold_accounts_are_offered(tmp_path, action):
    out = tab(tmp_path, f"dfctl foothold {action} ")
    assert all(account in out for account in ("all", "main", "burst")), out


def test_foothold_account_completes_from_a_prefix(tmp_path):
    assert "dfctl foothold restart burst" in tab(tmp_path, "dfctl foothold restart b")
