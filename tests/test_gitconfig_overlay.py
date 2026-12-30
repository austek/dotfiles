import os
import shutil
import subprocess
from pathlib import Path

import pytest

GITCONFIG = Path(__file__).resolve().parent.parent / "git" / ".gitconfig"

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git not installed")


def _include_paths() -> dict[str, list[str]]:
    out = subprocess.run(
        ["git", "config", "--file", str(GITCONFIG), "--get-regexp", r"^includeif\..*\.path$"],
        capture_output=True, text=True, check=True,
    ).stdout
    paths: dict[str, list[str]] = {}
    for line in out.splitlines():
        key, _, value = line.partition(" ")
        paths.setdefault(key, []).append(value)
    return paths


def test_every_work_include_lists_only_the_overlay_path():
    paths = _include_paths()
    assert len(paths) == 3
    for values in paths.values():
        assert values == ["~/.dotfiles-overlay/git/gitconfig-work"]


def _work_email(home: Path, overlay: str | None) -> str:
    """The user.email git resolves in a repo with a Collibra remote, with the overlay's work config present or not."""
    if overlay is not None:
        (home / ".dotfiles-overlay" / "git").mkdir(parents=True)
        (home / ".dotfiles-overlay" / "git" / "gitconfig-work").write_text(f"[user]\n\temail = {overlay}\n")
    repo = home / "repo"
    repo.mkdir()
    env = {"PATH": os.environ["PATH"], "HOME": str(home), "GIT_CONFIG_GLOBAL": str(GITCONFIG), "GIT_CONFIG_NOSYSTEM": "1"}
    subprocess.run(["git", "init", "-q"], cwd=repo, env=env, check=True)
    subprocess.run(["git", "remote", "add", "origin", "https://github.com/collibra/x.git"], cwd=repo, env=env, check=True)
    result = subprocess.run(["git", "config", "user.email"], cwd=repo, env=env, capture_output=True, text=True, check=False)
    return result.stdout.strip()


def test_the_overlay_identity_is_used_when_the_overlay_exists(tmp_path):
    assert _work_email(tmp_path, "overlay@example.com") == "overlay@example.com"


def test_a_legacy_checkout_is_not_read(tmp_path):
    (tmp_path / ".dotfiles-private" / "git").mkdir(parents=True)
    (tmp_path / ".dotfiles-private" / "git" / "gitconfig-work").write_text("[user]\n\temail = legacy@example.com\n")
    assert _work_email(tmp_path, None) == ""


def test_the_overlay_email_wins_over_the_local_file(tmp_path):
    (tmp_path / ".gitconfig.local").write_text("[user]\n\temail = local@example.com\n")
    assert _work_email(tmp_path, "overlay@example.com") == "overlay@example.com"
