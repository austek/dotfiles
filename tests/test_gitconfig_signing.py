import os
import shutil
import subprocess
from pathlib import Path

import pytest
from dotfiles_setup.identity import ensure_git_identity

GITCONFIG = Path(__file__).resolve().parent.parent / "git" / ".gitconfig"
SIGNING_KEYS = ("commit.gpgsign", "tag.gpgsign")

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


def _git(home: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "GIT_CONFIG_GLOBAL": str(GITCONFIG), "GIT_CONFIG_NOSYSTEM": "1"}
    return subprocess.run(["git", *args], cwd=home / "repo", env=env, capture_output=True, text=True, check=False)


@pytest.fixture
def home(tmp_path):
    (tmp_path / "repo").mkdir()
    assert _git(tmp_path, "init", "-q").returncode == 0
    return tmp_path


@pytest.mark.parametrize("key", SIGNING_KEYS)
def test_the_local_file_can_turn_signing_off(home, key):
    section = key.split(".")[0]
    (home / ".gitconfig.local").write_text(f"[{section}]\n\tgpgsign = false\n")
    assert _git(home, "config", "--type=bool", key).stdout.strip() == "false"


@pytest.mark.parametrize("key", SIGNING_KEYS)
def test_a_key_without_signing_settings_still_signs(home, key):
    (home / ".gitconfig.local").write_text("[user]\n\tsigningkey = ~/.ssh/id_ed25519.pub\n")
    assert _git(home, "config", "--type=bool", key).stdout.strip() == "true"


def _answer_without_key(label: str) -> str:
    return "" if "signing key" in label else "ada@example.com"


def test_commit_and_tag_work_without_a_signing_key(home):
    ensure_git_identity(gitconfig_local=home / ".gitconfig.local", prompt=_answer_without_key)
    commit = _git(home, "commit", "--allow-empty", "-m", "x")
    tag = _git(home, "tag", "-a", "v1", "-m", "x")
    assert (commit.returncode, tag.returncode) == (0, 0), commit.stderr + tag.stderr


def test_reconfigure_repairs_a_file_written_without_a_key(home):
    local = home / ".gitconfig.local"
    local.write_text("[user]\n\tname = Ada\n\temail = ada@example.com\n")
    assert "user.signingkey" in _git(home, "commit", "--allow-empty", "-m", "x").stderr
    ensure_git_identity(gitconfig_local=local, prompt=_answer_without_key, force=True)
    assert _git(home, "commit", "--allow-empty", "-m", "x").returncode == 0
