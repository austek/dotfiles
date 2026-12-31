import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import pytest
from dotfiles_setup.identity import (
    CurrentSigning,
    Identity,
    Signing,
    ensure_git_identity,
    has_includes,
    overlay_supplies_identity,
    read_identity,
    read_signing,
    write_identity,
)
from dotfiles_setup.log import Logger
from dotfiles_setup.tooling import Tooling

ADA = Identity("Ada", "ada@example.com")


@pytest.fixture
def tooling(tmp_path):
    return Tooling(Logger(dry_run=False), tmp_path)


@pytest.fixture
def target(tmp_path):
    return tmp_path / ".gitconfig.local"


def _values(path):
    def read(key):
        argv = ["git", "config", "--file", str(path), "--get", key]
        return subprocess.run(argv, capture_output=True, text=True, check=False).stdout.strip()

    return read("gpg.format"), read("commit.gpgsign"), read("tag.gpgsign")


def _fake_prompt(answers):
    def prompt(label):
        return answers[label]
    return prompt


def test_writes_gitconfig_local_from_prompted_values(tmp_path):
    target = tmp_path / ".gitconfig.local"
    prompt = _fake_prompt({
        "Git user.name: ": "Ada Lovelace",
        "Git user.email: ": "ada@example.com",
        "SSH signing key path (blank to skip commit signing): ": "",
    })
    result = ensure_git_identity(gitconfig_local=target, prompt=prompt)
    assert result == target
    text = target.read_text()
    assert "name = Ada Lovelace" in text
    assert "email = ada@example.com" in text


def test_skips_prompting_when_file_already_exists(tmp_path):
    target = tmp_path / ".gitconfig.local"
    target.write_text("[user]\n\tname = Existing\n\temail = existing@example.com\n")

    def prompt(label):
        raise AssertionError(f"should not prompt when file exists, asked: {label}")

    result = ensure_git_identity(gitconfig_local=target, prompt=prompt)
    assert result == target
    assert "Existing" in target.read_text()


def test_force_reprompts_even_when_file_exists(tmp_path):
    target = tmp_path / ".gitconfig.local"
    target.write_text("[user]\n\tname = Old\n\temail = old@example.com\n")
    prompt = _fake_prompt({
        "Git user.name: ": "New Name",
        "Git user.email: ": "new@example.com",
        "SSH signing key path (blank to skip commit signing): ": "",
    })
    ensure_git_identity(gitconfig_local=target, prompt=prompt, force=True)
    text = target.read_text()
    assert "New Name" in text
    assert "Old" not in text


def test_strips_whitespace_from_prompted_values(tmp_path):
    target = tmp_path / ".gitconfig.local"
    prompt = _fake_prompt({
        "Git user.name: ": "  Padded Name  ",
        "Git user.email: ": " pad@example.com ",
        "SSH signing key path (blank to skip commit signing): ": "",
    })
    ensure_git_identity(gitconfig_local=target, prompt=prompt)
    text = target.read_text()
    assert "name = Padded Name\n" in text
    assert "email = pad@example.com\n" in text


def test_writes_signing_block_only_when_signing_key_given(tmp_path):
    target = tmp_path / ".gitconfig.local"
    prompt = _fake_prompt({
        "Git user.name: ": "Ada Lovelace",
        "Git user.email: ": "ada@example.com",
        "SSH signing key path (blank to skip commit signing): ": "~/.ssh/id_ed25519.pub",
    })
    ensure_git_identity(gitconfig_local=target, prompt=prompt)
    text = target.read_text()
    assert "signingkey = ~/.ssh/id_ed25519.pub" in text
    assert "[commit]\n\tgpgsign = true\n[gpg]\n\tformat = ssh\n" in text


@pytest.mark.parametrize("answer", ["", "   "], ids=["empty", "spaces"])
def test_turns_signing_off_when_signing_key_blank(tmp_path, answer):
    target = tmp_path / ".gitconfig.local"
    prompt = _fake_prompt({
        "Git user.name: ": "Ada Lovelace",
        "Git user.email: ": "ada@example.com",
        "SSH signing key path (blank to skip commit signing): ": answer,
    })
    ensure_git_identity(gitconfig_local=target, prompt=prompt)
    assert target.read_text() == (
        "[user]\n\tname = Ada Lovelace\n\temail = ada@example.com\n"
        "[commit]\n\tgpgsign = false\n[tag]\n\tgpgsign = false\n"
    )


def _unreachable_prompt(label):
    raise AssertionError(f"should not prompt when overlay provides identity, asked: {label}")


def test_symlinks_to_overlay_identity_without_prompting(tmp_path):
    target = tmp_path / ".gitconfig.local"
    overlay_root = tmp_path / "dotfiles-private"
    (overlay_root / "git").mkdir(parents=True)
    overlay_identity = overlay_root / "git" / "gitconfig.local"
    overlay_identity.write_text("[user]\n\tname = Overlay Name\n\temail = overlay@example.com\n")

    result = ensure_git_identity(gitconfig_local=target, prompt=_unreachable_prompt, overlay_root=overlay_root)
    assert result == target
    assert target.is_symlink()
    assert target.resolve() == overlay_identity.resolve()


def test_overlay_identity_replaces_existing_plain_file(tmp_path):
    target = tmp_path / ".gitconfig.local"
    target.write_text("[user]\n\tname = Stale\n\temail = stale@example.com\n")
    overlay_root = tmp_path / "dotfiles-private"
    (overlay_root / "git").mkdir(parents=True)
    overlay_identity = overlay_root / "git" / "gitconfig.local"
    overlay_identity.write_text("[user]\n\tname = Overlay Name\n\temail = overlay@example.com\n")

    ensure_git_identity(gitconfig_local=target, prompt=_unreachable_prompt, overlay_root=overlay_root)
    assert target.is_symlink()
    assert "Overlay Name" in target.read_text()


def test_overlay_identity_symlink_is_idempotent(tmp_path):
    target = tmp_path / ".gitconfig.local"
    overlay_root = tmp_path / "dotfiles-private"
    (overlay_root / "git").mkdir(parents=True)
    overlay_identity = overlay_root / "git" / "gitconfig.local"
    overlay_identity.write_text("[user]\n\tname = Overlay Name\n\temail = overlay@example.com\n")

    ensure_git_identity(gitconfig_local=target, prompt=_unreachable_prompt, overlay_root=overlay_root)
    ensure_git_identity(gitconfig_local=target, prompt=_unreachable_prompt, overlay_root=overlay_root)
    assert target.is_symlink()
    assert target.resolve() == overlay_identity.resolve()


def test_falls_back_to_prompt_when_overlay_lacks_identity_file(tmp_path):
    target = tmp_path / ".gitconfig.local"
    overlay_root = tmp_path / "dotfiles-private"
    overlay_root.mkdir()
    prompt = _fake_prompt({
        "Git user.name: ": "Ada Lovelace",
        "Git user.email: ": "ada@example.com",
        "SSH signing key path (blank to skip commit signing): ": "",
    })
    result = ensure_git_identity(gitconfig_local=target, prompt=prompt, overlay_root=overlay_root)
    assert not result.is_symlink()
    assert "Ada Lovelace" in result.read_text()


def test_a_dangling_identity_symlink_is_replaced_by_a_prompted_file(tmp_path):
    target = tmp_path / ".gitconfig.local"
    target.symlink_to(tmp_path / "gone-overlay" / "gitconfig.local")
    prompt = _fake_prompt({
        "Git user.name: ": "Ada Lovelace",
        "Git user.email: ": "ada@example.com",
        "SSH signing key path (blank to skip commit signing): ": "",
    })
    result = ensure_git_identity(gitconfig_local=target, prompt=prompt)
    assert not result.is_symlink()
    assert "Ada Lovelace" in result.read_text()


def test_overlay_identity_symlink_target_is_absolute_for_relative_overlay_root(tmp_path, monkeypatch):
    overlay = tmp_path / "overlay"
    (overlay / "git").mkdir(parents=True)
    (overlay / "git" / "gitconfig.local").write_text("[user]\n\tname = x\n")
    monkeypatch.chdir(tmp_path)
    target = tmp_path / "home" / ".gitconfig.local"

    ensure_git_identity(gitconfig_local=target, overlay_root=Path("overlay"))

    assert Path(os.readlink(target)).is_absolute()


def test_write_keeps_other_settings_and_odd_names(tooling, target):
    target.write_text("[core]\n\teditor = vim\n[user]\n\tname = Old\n")
    odd = Identity('Ada "Countess" #1; L', "ada@example.com")
    assert write_identity(tooling, target, odd, Signing.OFF)
    assert read_identity(tooling, target) == odd
    assert "editor = vim" in target.read_text()


def test_write_with_a_key_signs_and_off_stops_signing(tooling, target):
    key = target.parent / "id_ed25519.pub"
    assert write_identity(tooling, target, ADA, key)
    assert read_signing(tooling, target) == CurrentSigning(str(key), on=True, commits_with_ssh=True)
    assert _values(target) == ("ssh", "true", "true")
    assert write_identity(tooling, target, ADA, Signing.OFF)
    assert read_signing(tooling, target).off
    assert _values(target)[1:] == ("false", "false")


def test_duplicate_and_commented_lines(tooling, target):
    target.write_text("[user]\n\tname = a\n\tname = b\n\temail = ada@example.com ; mine\n")
    assert write_identity(tooling, target, ADA, Signing.KEEP)
    assert read_identity(tooling, target) == ADA
    assert "; mine" in target.read_text()


def test_keep_leaves_signing_alone(tooling, target):
    target.write_text("[user]\n\tsigningkey = ABC\n[gpg]\n\tformat = openpgp\n")
    write_identity(tooling, target, ADA, Signing.KEEP)
    assert read_signing(tooling, target) == CurrentSigning("ABC", on=True)
    assert "openpgp" in target.read_text()


@pytest.mark.parametrize(("value", "off"), [("no", True), ("0", True), ("yes", False)])
def test_signing_reads_every_boolean_spelling(tooling, target, value, off):
    target.write_text(f"[commit]\n\tgpgsign = {value}\n")
    assert read_signing(tooling, target) == CurrentSigning("", off=off, on=not off)


@pytest.mark.parametrize(("content", "expected"), [
    ("[tag]\n\tgpgsign = true\n", CurrentSigning("", on=True, only_tags_set=True)),
    ("[commit]\n\tgpgsign = false\n[tag]\n\tgpgSign = yes\n", CurrentSigning("", on=True, tags_only=True)),
    ('[gpg "ssh"]\n\tdefaultKeyCommand = ssh-add -L\n', CurrentSigning("", on=True)),
], ids=["tag", "tag-only", "key-command"])
def test_tag_signing_and_a_key_command_count_as_signing(tooling, target, content, expected):
    target.write_text(content)
    assert read_signing(tooling, target) == expected


def test_commits_off_keeps_the_tag_setting(tooling, target):
    target.write_text("[tag]\n\tgpgsign = true\n")
    assert write_identity(tooling, target, ADA, Signing.COMMITS_OFF)
    assert _values(target)[1:] == ("false", "true")


def test_a_value_that_is_not_utf_8_is_read_and_kept(tooling, target):
    content = b'[user]\n\tname = Ad\xe9\n\temail = ada@example.com\n'
    target.write_bytes(content)
    identity = read_identity(tooling, target)
    assert identity == Identity("Ad\ufffd", "ada@example.com")
    assert write_identity(tooling, target, identity, Signing.KEEP)
    assert target.read_bytes() == content


def test_an_include_with_a_path_that_is_not_utf_8_is_found(tooling, target):
    target.write_bytes(b'[includeIf "gitdir:~/caf\xe9/"]\n\tpath = work\n')
    assert has_includes(tooling, target)


@pytest.mark.parametrize(("content", "expected"), [
    ("[include]\n\tpath = work\n", True),
    ('[user]\n\tname = Ada\n[includeIf "gitdir:~/work/"]\n\tpath = work\n', True),
    ("[Include]\n\tpath = missing\n", True),
    ("[user]\n\tname = include.path\n", False),
    ("# [include]\n", False),
])
def test_includes_are_found(tooling, target, content, expected):
    target.write_text(content)
    assert has_includes(tooling, target) is expected


def test_a_missing_file_has_no_includes(tooling, target):
    assert not has_includes(tooling, target)


def test_write_replaces_a_dangling_link(tooling, target):
    target.symlink_to(target.parent / "gone")
    assert write_identity(tooling, target, ADA, Signing.OFF)
    assert not target.is_symlink()


def test_a_missing_file_reads_as_empty(tooling, target):
    assert read_identity(tooling, target) == Identity("", "")
    assert read_signing(tooling, target) == CurrentSigning("", off=False)


def test_an_unreadable_config_fails_the_write(tooling, target):
    target.write_text("[user\n")
    assert not write_identity(tooling, target, ADA, Signing.OFF)
    assert target.read_text() == "[user\n"


def test_overlay_supplies_identity_only_with_the_file(tmp_path):
    assert not overlay_supplies_identity(None)
    assert not overlay_supplies_identity(tmp_path)
    (tmp_path / "git").mkdir()
    (tmp_path / "git" / "gitconfig.local").write_text("")
    assert overlay_supplies_identity(tmp_path)


_NOW = datetime(2030, 1, 2, 3, 4, 5, tzinfo=UTC)


def _overlay_with_identity(tmp_path):
    overlay_root = tmp_path / "overlay"
    (overlay_root / "git").mkdir(parents=True)
    (overlay_root / "git" / "gitconfig.local").write_text("[user]\n\tname = Overlay Name\n")
    return overlay_root


def _backups(target):
    return sorted(target.parent.glob(f"{target.name}.bak-*"))


def test_overlay_identity_keeps_and_reports_a_copy_of_the_file_it_replaces(tmp_path):
    target = tmp_path / ".gitconfig.local"
    target.write_text("[user]\n\tname = Mine\n")
    target.chmod(0o600)
    reported = []

    ensure_git_identity(
        gitconfig_local=target, overlay_root=_overlay_with_identity(tmp_path),
        clock=lambda: _NOW, report=reported.append,
    )

    copy = tmp_path / ".gitconfig.local.bak-20300102030405"
    assert _backups(target) == [copy]
    assert copy.read_text() == "[user]\n\tname = Mine\n"
    assert copy.stat().st_mode & 0o777 == 0o600
    assert len(reported) == 1
    assert str(copy) in reported[0]


def test_overlay_identity_never_overwrites_an_earlier_copy(tmp_path):
    target = tmp_path / ".gitconfig.local"
    target.write_text("second\n")
    earlier = tmp_path / ".gitconfig.local.bak-20300102030405"
    earlier.write_text("first\n")

    ensure_git_identity(gitconfig_local=target, overlay_root=_overlay_with_identity(tmp_path), clock=lambda: _NOW)

    assert [path.read_text() for path in _backups(target)] == ["first\n", "second\n"]


@pytest.mark.parametrize("exists", [True, False], ids=["live-link", "dangling-link"])
def test_overlay_identity_keeps_no_copy_of_a_symlink(tmp_path, exists):
    other = tmp_path / "other"
    if exists:
        other.write_text("[user]\n\tname = Other\n")
    target = tmp_path / ".gitconfig.local"
    target.symlink_to(other)
    reported = []

    ensure_git_identity(
        gitconfig_local=target, overlay_root=_overlay_with_identity(tmp_path), report=reported.append,
    )

    assert "Overlay Name" in target.read_text()
    assert _backups(target) == []
    assert reported == []
    assert other.exists() == exists


def test_overlay_identity_leaves_the_file_when_the_copy_fails(tmp_path, monkeypatch):
    target = tmp_path / ".gitconfig.local"
    target.write_text("mine\n")
    overlay_root = _overlay_with_identity(tmp_path)

    def full_disk(source, wanted):
        raise OSError("No space left on device")

    monkeypatch.setattr("dotfiles_setup.fsutil.keep_copy", full_disk)
    with pytest.raises(OSError, match="No space left"):
        ensure_git_identity(gitconfig_local=target, overlay_root=overlay_root)
    assert not target.is_symlink()
    assert target.read_text() == "mine\n"
