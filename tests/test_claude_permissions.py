import fnmatch
import importlib.util
import json
from pathlib import Path

import pytest
from dotfiles_setup import path_dirs
from dotfiles_setup.result import Ok

ROOT =Path(__file__).resolve().parent.parent
SETTINGS = json.loads((ROOT / "claude" / ".claude" / "settings.json").read_text())
HOOK_PATH = ROOT / "claude" / ".claude" / "hooks" / "allow-compound-bash.py"


def test_the_public_settings_grant_no_auto_mode_or_trust():
    assert "defaultMode" not in SETTINGS["permissions"]
    assert not {"autoMode", "skipAutoPermissionPrompt"} & SETTINGS.keys()


def _hook():
    spec = importlib.util.spec_from_file_location("allow_compound_bash", HOOK_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _bash_rules(kind):
    return [e[5:-1] for e in SETTINGS["permissions"].get(kind, []) if e.startswith("Bash(")]


@pytest.mark.parametrize("command", ["find", "xargs", "sed", "fd"])
def test_commands_that_run_or_write_arbitrary_files_are_not_auto_approved(command):
    assert not [r for r in _bash_rules("allow") if r.split()[0] == command]


def test_no_gh_api_rule_auto_approves_a_wildcard_endpoint():
    assert not [r for r in _bash_rules("allow") if r.startswith("gh api")]


@pytest.mark.parametrize("command", [
    "git push origin main",
    "git push origin master",
    "git push origin HEAD:main",
    "git push origin HEAD:master",
    "git push origin HEAD:refs/heads/main",
    "git push origin refs/heads/master",
    "rtk git push origin main",
    "rtk git push origin HEAD:main",
    "rtk git push origin HEAD:refs/heads/master",
])
def test_pushes_to_a_protected_branch_are_denied(command):
    assert any(fnmatch.fnmatchcase(command, rule) for rule in _bash_rules("deny"))


@pytest.mark.parametrize("command", ["git push origin feature/main_menu_fix", "git push -u origin chore/x"])
def test_pushes_to_other_branches_are_not_denied(command):
    assert not any(fnmatch.fnmatchcase(command, rule) for rule in _bash_rules("deny"))


@pytest.mark.parametrize("command", ["rg --pre ./x foo", "rg -n --pre=./x foo", "rg foo --pre ./x"])
def test_rg_with_pre_prompts_wherever_the_flag_sits(command):
    patterns = [_hook().to_regex(r) for r in _bash_rules("ask")]
    assert _hook().matches(command, patterns)


@pytest.mark.parametrize("command", ["rg foo", "rg -n 'prefix' src"])
def test_plain_rg_does_not_prompt(command):
    patterns = [_hook().to_regex(r) for r in _bash_rules("ask")]
    assert not _hook().matches(command, patterns)


def _path_list():
    result = path_dirs.load(ROOT, None)
    assert isinstance(result, Ok), result
    return result.value


def test_settings_carry_no_path_of_their_own_because_it_comes_from_the_single_list():
    assert "PATH" not in SETTINGS.get("env", {})


def test_path_is_portable_and_keeps_the_system_directories():
    entries = _path_list()
    assert "~/.local/bin" in entries
    assert {"/usr/local/bin", "/usr/bin", "/bin"} <= set(entries)
    assert not any(entry.startswith("/home/") for entry in entries)


def test_path_reaches_sonar_through_the_user_bin_dir_link_only():
    assert not any("sonarqube-cli" in entry for entry in _path_list())
