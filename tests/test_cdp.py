import shutil
import subprocess
from pathlib import Path

import pytest

CDP = Path(__file__).resolve().parent.parent / "omz" / ".oh-my-zsh" / "custom" / "cdp.zsh"

ZSH = shutil.which("zsh")

pytestmark = pytest.mark.skipif(ZSH is None, reason="zsh not installed")


def _cdp(root: Path, args: str) -> subprocess.CompletedProcess:
    script = f'source "$1"; cdp {args}; print -r -- "$? $PWD"'
    return subprocess.run(
        [ZSH, "-f", "-c", script, "cdp-test", str(CDP)],
        env={"WORKSPACE_ROOT": str(root), "HOME": str(root), "PATH": "/usr/bin:/bin"},
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )


def _project(root: Path, group: str, name: str) -> Path:
    path = root / group / name
    path.mkdir(parents=True)
    return path


def test_cdp_enters_the_project_in_any_group(tmp_path):
    target = _project(tmp_path, "collibra-dp", "data-notebook")
    result = _cdp(tmp_path, "data-notebook")
    assert result.stdout.strip() == f"0 {target}"


def test_cdp_fails_for_an_unknown_project(tmp_path):
    _project(tmp_path, "austek", "dotfiles")
    result = _cdp(tmp_path, "missing")
    assert result.stdout.strip() == f"1 {tmp_path}"
    assert "no project named missing" in result.stderr


def test_cdp_lists_every_match_and_stays_put_when_the_name_is_ambiguous(tmp_path):
    first = _project(tmp_path, "oss", "tool")
    second = _project(tmp_path, "scratch", "tool")
    result = _cdp(tmp_path, "tool")
    assert result.stdout.strip() == f"1 {tmp_path}"
    assert str(first) in result.stderr
    assert str(second) in result.stderr


@pytest.mark.parametrize("args", ["", "../austek", "oss/tool", ".", ".."])
def test_cdp_rejects_a_missing_or_nested_name(tmp_path, args):
    _project(tmp_path, "oss", "tool")
    result = _cdp(tmp_path, args)
    assert result.stdout.strip() == f"2 {tmp_path}"
    assert "Usage: cdp <project>" in result.stderr
