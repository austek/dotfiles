import os
import stat
from unittest.mock import Mock

import pytest
from dotfiles_setup.secrets_file import has_secret, is_valid, set_secret


@pytest.mark.parametrize(("before", "after"), [
    (b"", b"GITHUB_TOKEN=new\n"),
    (b"A=1", b"A=1\nGITHUB_TOKEN=new\n"),
    (b"A=1\nexport GITHUB_TOKEN='old'\nB=\xff\n", b"A=1\nGITHUB_TOKEN=new\nB=\xff\n"),
    (b"GITHUB_TOKEN=a\nB=2\nGITHUB_TOKEN=b\n", b"GITHUB_TOKEN=new\nB=2\n"),
    (b"A=1\n\nGITHUB_TOKEN=a\n", b"A=1\n\nGITHUB_TOKEN=new\n"),
    (b"# GITHUB_TOKEN=x\nMY_GITHUB_TOKEN=y\n", b"# GITHUB_TOKEN=x\nMY_GITHUB_TOKEN=y\nGITHUB_TOKEN=new\n"),
])
def test_only_the_matching_line_changes(tmp_path, before, after):
    path = tmp_path / "secrets.env"
    path.write_bytes(before)
    set_secret(path, "GITHUB_TOKEN", "new")
    assert path.read_bytes() == after
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_a_symlink_stays_a_symlink(tmp_path):
    real, link = tmp_path / "real.env", tmp_path / "secrets.env"
    real.write_text("A=1\n")
    link.symlink_to(real)
    set_secret(link, "GITHUB_TOKEN", "new")
    assert link.is_symlink()
    assert real.read_text() == "A=1\nGITHUB_TOKEN=new\n"


@pytest.mark.parametrize("value", ["", "a b", "$(id)", "a\nB=1", "a\n", "a'b", "é"])
def test_an_unsafe_value_is_refused_and_not_repeated(tmp_path, value):
    path = tmp_path / "secrets.env"
    path.write_text("A=1\n")
    assert not is_valid(value)
    with pytest.raises(ValueError, match="^GITHUB_TOKEN: unsupported characters$"):
        set_secret(path, "GITHUB_TOKEN", value)
    assert path.read_text() == "A=1\n"


def test_a_token_shaped_value_is_valid():
    assert is_valid("sk-ant-api03_A.b-9")


@pytest.mark.parametrize("name", ["pipe", "link"])
def test_a_pipe_has_no_secret_and_is_not_read(tmp_path, monkeypatch, name):
    os.mkfifo(tmp_path / "pipe")
    (tmp_path / "link").symlink_to(tmp_path / "pipe")
    monkeypatch.setattr("pathlib.Path.read_bytes", Mock(side_effect=AssertionError("a read would block")))
    assert not has_secret(tmp_path / name, "GITHUB_TOKEN")


def test_a_symlink_to_a_regular_file_is_read(tmp_path):
    (tmp_path / "real.env").write_text("GITHUB_TOKEN=x\n")
    (tmp_path / "secrets.env").symlink_to(tmp_path / "real.env")
    assert has_secret(tmp_path / "secrets.env", "GITHUB_TOKEN")


def test_a_failed_replace_leaves_no_copy(tmp_path, monkeypatch):
    path = tmp_path / "secrets.env"
    path.write_text("A=1\n")
    monkeypatch.setattr("dotfiles_setup.secrets_file.os.replace", Mock(side_effect=OSError("full")))
    with pytest.raises(OSError, match="full"):
        set_secret(path, "GITHUB_TOKEN", "new")
    assert list(tmp_path.iterdir()) == [path]
    assert path.read_text() == "A=1\n"


@pytest.mark.parametrize(("content", "present"), [
    ("GITHUB_TOKEN=x\n", True), ("export GITHUB_TOKEN='x'\n", True),
    ("GITHUB_TOKEN=\n", False), ("GITHUB_TOKEN=''\n", False), ("#GITHUB_TOKEN=x\n", False),
    ("GITHUB_TOKEN=x\nGITHUB_TOKEN=\n", False),
])
def test_has_secret(tmp_path, content, present):
    path = tmp_path / "secrets.env"
    path.write_text(content)
    assert has_secret(path, "GITHUB_TOKEN") is present


def test_a_missing_file_has_no_secret(tmp_path):
    assert not has_secret(tmp_path / "secrets.env", "GITHUB_TOKEN")
