import pytest
from _zsh_pty import OMZ_COMPLETIONS, ZSH
from _zsh_pty import tab as _tab

pytestmark = pytest.mark.skipif(ZSH is None, reason="zsh not installed")


def tab(tmp_path, line):
    home = tmp_path / "home"
    for project in ("austek/dotfiles", "austek/homelab", "oss/zsh-thing"):
        (tmp_path / "ws" / project).mkdir(parents=True, exist_ok=True)
    for account in ("work", "burst"):
        (home / f".claude-{account}").mkdir(parents=True, exist_ok=True)
    for spike in ("retry-loop", "parser"):
        (home / ".claude" / "scratches" / "spikes" / f"spike-{spike}").mkdir(parents=True, exist_ok=True)
    return _tab(home, line, OMZ_COMPLETIONS, env={"WORKSPACE_ROOT": str(tmp_path / "ws")})


@pytest.mark.parametrize("command", ["cdp", "iload"])
def test_workspace_projects_are_offered(tmp_path, command):
    out = tab(tmp_path, f"{command} ")
    assert all(name in out for name in ("dotfiles", "homelab", "zsh-thing")), out


def test_a_workspace_project_completes_from_a_prefix(tmp_path):
    assert "cdp zsh-thing" in tab(tmp_path, "cdp zs")


def test_a_project_name_with_a_colon_completes_in_full(tmp_path):
    (tmp_path / "ws" / "oss" / "api:v2").mkdir(parents=True)
    assert "cdp api:v2" in tab(tmp_path, "cdp ap")


def test_an_account_name_with_a_colon_completes_in_full(tmp_path):
    (tmp_path / "home" / ".claude-team:a").mkdir(parents=True)
    assert "claude-otel-env team:a" in tab(tmp_path, "claude-otel-env te")


@pytest.mark.parametrize("command", ["claude-account-link", "claude-account-seed"])
def test_link_and_seed_skip_names_they_refuse(tmp_path, command):
    for name in ("team:a", "Upper", "main"):
        (tmp_path / "home" / f".claude-{name}").mkdir(parents=True)
    out = tab(tmp_path, f"{command} ")
    assert "work" in out, out
    assert "team:a" not in out, out
    assert "Upper" not in out, out
    assert "main" not in out, out


def test_a_spike_name_with_a_colon_completes_in_full(tmp_path):
    (tmp_path / "home" / ".claude" / "scratches" / "spikes" / "spike-db:pool").mkdir(parents=True)
    assert "cspike-clean db:pool" in tab(tmp_path, "cspike-clean db")


def test_a_second_project_is_not_offered(tmp_path):
    assert "zsh-thing" not in tab(tmp_path, "cdp dotfiles ")


@pytest.mark.parametrize("line", ["git-tidy --", "git tidy --"])
def test_git_tidy_options_are_offered(tmp_path, line):
    out = tab(tmp_path, line)
    assert all(option in out for option in ("--dry-run", "--yes", "--no-fetch", "--base", "--help")), out


def test_claude_otel_env_offers_every_account(tmp_path):
    out = tab(tmp_path, "claude-otel-env ")
    assert all(account in out for account in ("main", "work", "burst")), out


@pytest.mark.parametrize("command", ["claude-account-link", "claude-account-seed"])
def test_link_and_seed_offer_every_account_but_main(tmp_path, command):
    out = tab(tmp_path, f"{command} ")
    assert "work" in out, out
    assert "burst" in out, out
    assert "main" not in out, out


def test_cspike_clean_offers_the_spike_names(tmp_path):
    out = tab(tmp_path, "cspike-clean ")
    assert "retry-loop" in out, out
    assert "parser" in out, out
    assert "spike-parser" not in out, out
    assert "spike-retry-loop" not in out, out
