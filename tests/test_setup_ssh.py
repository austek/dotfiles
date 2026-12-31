import os
import stat
from pathlib import Path
from types import SimpleNamespace

import pytest
from cli_support import ScriptedPrompts
from dotfiles_setup.log import Logger
from dotfiles_setup.setup_ssh import (
    KeyEvents,
    ask_key,
    can_create,
    local_conf_lines,
    usable_keys,
)
from dotfiles_setup.tooling import Tooling

ACCEPTED = "Hi ada! You've successfully authenticated, but GitHub does not provide shell access."
PRIVATE = "-----BEGIN RSA PRIVATE KEY-----\n"
DENIED = "Warning: added a host\ngit@github.com: Permission denied (publickey)."


def _accepting(key):
    return f"debug1: Server accepts key: {key} ED25519 SHA256:x explicit\n{ACCEPTED}\ndebug1: Exit status 1"


def _check(key):
    options = ("IdentitiesOnly=yes", "IdentityAgent=none", "ControlPath=none", "FingerprintHash=sha256")
    only_this_key = [part for option in options for part in ("-o", option)]
    return ["ssh", "-v", "-T", "-o", "ConnectTimeout=10", *only_this_key, "-i", str(key), "git@github.com"]


class Runner:
    """Creates key files for ssh-keygen and answers each GitHub check with the next message."""

    def __init__(self, *checks, codes=None, public="", gh_message=None):
        self.calls = []
        self.gh_message = gh_message
        self.public = public
        self.checks = list(checks)
        self.codes = codes or {}

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        code = self.codes.get(argv[0], 0)
        if argv[0] == "ssh":
            return SimpleNamespace(returncode=1, stdout=None, stderr=self.checks.pop(0))
        if argv[:2] == ["ssh-keygen", "-y"]:
            return SimpleNamespace(returncode=code, stdout=self.public.encode("latin-1"))
        if argv[0] == "ssh-keygen" and code == 0:
            _pair(Path(argv[-1]).parent, Path(argv[-1]).name)
        return SimpleNamespace(returncode=code, stdout=None, stderr=self.gh_message)

    def argvs(self, program):
        return [argv for argv, _ in self.calls if argv[0] == program]


@pytest.fixture(autouse=True)
def which(monkeypatch):
    found = {}
    monkeypatch.setattr("dotfiles_setup.setup_ssh.shutil.which", found.get)
    return found


@pytest.fixture
def ssh_dir(tmp_path):
    directory = tmp_path / ".ssh"
    directory.mkdir()
    return directory


def _pair(directory, name):
    (directory / name).write_text("private")
    (directory / f"{name}.pub").write_text(f"ssh-ed25519 AAAA {name}\n")


def _ask(home, runner, *answers):
    scripted = ScriptedPrompts(*answers)
    return ask_key(Tooling(Logger(dry_run=False), home, run=runner), scripted.prompts), scripted.labels


def test_usable_keys_need_the_private_file_and_put_ed25519_first(tmp_path, ssh_dir):
    for name in ("id_rsa", "id_ed25519", "work"):
        _pair(ssh_dir, name)
    (ssh_dir / "old.pub").write_text("x")
    assert [key.name for key in usable_keys(tmp_path)] == ["id_ed25519.pub", "id_rsa.pub", "work.pub"]


@pytest.mark.parametrize(("leave", "hint"), [
    (lambda d: (d / "id_ed25519").write_text("x"), "Move ~/.ssh/id_ed25519 away"),
    (lambda d: (d / "id_ed25519.pub").write_text("x"), "Move ~/.ssh/id_ed25519.pub away"),
    (lambda d: (d / "id_ed25519").symlink_to(d / "gone"), "Move ~/.ssh/id_ed25519 away"),
], ids=["not-a-key", "lone-public", "dangling-link"])
def test_create_is_not_offered_over_an_existing_file(tmp_path, ssh_dir, capsys, leave, hint):
    leave(ssh_dir)
    runner = Runner()
    assert not can_create(tmp_path)
    step, _ = _ask(tmp_path, runner, "create", "skip")
    assert step is None
    assert runner.calls == []
    assert hint in capsys.readouterr().out


@pytest.mark.parametrize("kind", ["OPENSSH ", "RSA ", "ENCRYPTED ", ""])
def test_a_private_key_without_a_public_file_is_offered(tmp_path, ssh_dir, capsys, kind):
    _pair(ssh_dir, "id_ed25519")
    (ssh_dir / "server.pem").write_text(f"-----BEGIN {kind}PRIVATE KEY-----\n")
    for name in ("config", "known_hosts", "authorized_keys"):
        (ssh_dir / name).write_text("ssh-ed25519 AAAA x\n")
    (ssh_dir / "config.d").mkdir()
    step, labels = _ask(tmp_path, Runner(), "skip")
    shown = capsys.readouterr().out
    assert step is None
    assert "1) id_ed25519.pub" in shown
    assert "2) server.pem" in shown
    assert "3) skip" in shown
    assert "[id_ed25519.pub]" in labels[0]


PUBLIC = b"ssh-ed25519 AAAA ada"


@pytest.mark.parametrize("content", [
    PUBLIC + b"\n" + PRIVATE.encode(), PUBLIC + b"\r" + PRIVATE.encode(), b"\n" + PRIVATE.encode(),
    b"\xef\xbb\xbf" + PRIVATE.encode(), b"# mine\n" + PRIVATE.encode(), b"PuTTY-User-Key-File-3: ssh-ed25519\n",
    b"---- BEGIN SSH2 ENCRYPTED PRIVATE KEY ----\n", b"",
])
def test_a_file_with_more_than_a_public_key_is_not_usable(tmp_path, ssh_dir, content):
    _pair(ssh_dir, "work")
    (ssh_dir / "work.pub").write_bytes(content)
    assert usable_keys(tmp_path) == ()


@pytest.mark.parametrize("content", [
    PUBLIC, b"ssh-rsa AAAA+/x==\r\n", b"ecdsa-sha2-nistp256 AAAA a b\n", b"sk-ssh-ed25519@openssh.com AAAA caf\xe9\n",
])
def test_every_kind_of_public_key_is_usable(tmp_path, ssh_dir, content):
    _pair(ssh_dir, "work")
    (ssh_dir / "work.pub").write_bytes(content)
    assert usable_keys(tmp_path) == (ssh_dir / "work.pub",)


@pytest.mark.parametrize("spoil", [
    lambda public: public.write_text("ssh-ed25519 AAAA ada\n# note\n"),
    lambda public: public.symlink_to("gone"),
    lambda public: public.mkdir(),
], ids=["extra-line", "dangling-link", "directory"])
@pytest.mark.parametrize("name", ["id_ed25519", "server.pem"])
def test_a_bad_public_file_is_named_and_not_its_private_key(tmp_path, ssh_dir, capsys, name, spoil):
    (ssh_dir / name).write_text(PRIVATE)
    spoil(ssh_dir / f"{name}.pub")
    _ask(tmp_path, Runner(), "skip")
    shown = capsys.readouterr().out
    assert f"Move ~/.ssh/{name}.pub away" in shown
    assert f"Move ~/.ssh/{name} away" not in shown
    assert f"~/.ssh/{name} is not a usable key" not in shown


def test_moving_a_bad_public_file_away_offers_its_private_key(tmp_path, ssh_dir, capsys):
    (ssh_dir / "id_ed25519").write_text(PRIVATE)
    _ask(tmp_path, Runner(), "skip")
    shown = capsys.readouterr().out
    assert "1) id_ed25519 - use this key and create its .pub file" in shown
    assert "Move" not in shown


def test_a_good_key_pair_gets_no_repair_hint(tmp_path, ssh_dir, capsys):
    _pair(ssh_dir, "id_ed25519")
    (ssh_dir / "id_ed25519").write_text(PRIVATE)
    _ask(tmp_path, Runner(), "skip")
    assert "Move" not in capsys.readouterr().out


def test_a_private_key_named_like_a_public_one_is_never_offered(tmp_path, ssh_dir, capsys):
    (ssh_dir / "server.pub").write_text(PRIVATE)
    _pair(ssh_dir, "swapped")
    (ssh_dir / "swapped.pub").write_text(PRIVATE)
    _ask(tmp_path, Runner(), "skip")
    shown = capsys.readouterr().out
    assert "server.pub" not in shown
    assert "swapped.pub" not in shown


def test_a_pipe_in_the_ssh_directory_is_not_read(tmp_path, ssh_dir, capsys):
    os.mkfifo(ssh_dir / "agent")
    pipe = os.open(ssh_dir / "agent", os.O_RDWR)
    os.write(pipe, PRIVATE.encode())
    _ask(tmp_path, Runner(), "skip")
    os.close(pipe)
    assert "agent" not in capsys.readouterr().out


def test_a_key_comment_that_is_not_utf_8_is_kept(tmp_path, ssh_dir, capsys):
    (ssh_dir / "server.pem").write_text(PRIVATE)
    step, _ = _ask(tmp_path, Runner(DENIED, public="ssh-rsa AAAA caf\xe9\n"), "server.pem", "skip")
    assert step.read_bytes() == b"ssh-rsa AAAA caf\xe9\n"
    assert "ssh-rsa AAAA caf\ufffd" in capsys.readouterr().out


def test_picking_a_private_key_creates_its_public_file(tmp_path, ssh_dir):
    (ssh_dir / "server.pem").write_text(PRIVATE)
    runner = Runner(ACCEPTED, public="ssh-rsa AAAA server\n")
    step, _ = _ask(tmp_path, runner, "server.pem")
    argv, kwargs = runner.calls[0]
    assert argv == ["ssh-keygen", "-y", "-f", str(ssh_dir / "server.pem")]
    assert not {"input", "stdin", "stderr", "capture_output"} & set(kwargs)
    assert step == ssh_dir / "server.pem.pub"
    assert step.read_text() == "ssh-rsa AAAA server\n"
    assert runner.argvs("ssh") == [_check(ssh_dir / "server.pem")]


@pytest.mark.parametrize("name", ["create", "skip"])
def test_a_private_key_named_like_an_action_is_still_a_key(tmp_path, ssh_dir, name):
    (ssh_dir / name).write_text(PRIVATE)
    runner = Runner(ACCEPTED, public="ssh-rsa AAAA server\n")
    step, _ = _ask(tmp_path, runner, f"./{name}")
    assert runner.argvs("ssh-keygen") == [["ssh-keygen", "-y", "-f", str(ssh_dir / name)]]
    assert step == ssh_dir / f"{name}.pub"


def test_the_actions_work_beside_private_keys_with_their_names(tmp_path, ssh_dir):
    for name in ("create", "skip"):
        (ssh_dir / name).write_text(PRIVATE)
    assert _ask(tmp_path, Runner(), "skip")[0] is None
    assert _ask(tmp_path, Runner(ACCEPTED), "create", "")[0] == ssh_dir / "id_ed25519.pub"


def test_a_failed_public_file_returns_to_the_choice(tmp_path, ssh_dir, capsys):
    (ssh_dir / "server.pem").write_text(PRIVATE)
    step, labels = _ask(tmp_path, Runner(codes={"ssh-keygen": 255}), "server.pem", "skip")
    assert step is None
    assert len(labels) == 2
    assert not (ssh_dir / "server.pem.pub").exists()
    assert "Could not read the public key of ~/.ssh/server.pem" in capsys.readouterr().out


def test_enter_creates_a_new_key_when_only_other_private_keys_exist(tmp_path, ssh_dir):
    (ssh_dir / "server.pem").write_text(PRIVATE)
    step, _ = _ask(tmp_path, Runner(ACCEPTED), "", "")
    assert step == ssh_dir / "id_ed25519.pub"


def test_enter_creates_a_key_on_a_fresh_machine(tmp_path, capsys):
    runner = Runner(ACCEPTED)
    step, _ = _ask(tmp_path, runner, "", "")
    key = tmp_path / ".ssh" / "id_ed25519"
    argv, kwargs = runner.calls[0]
    assert argv == ["ssh-keygen", "-t", "ed25519", "-f", str(key)]
    assert not {"input", "stdin", "stdout", "stderr", "capture_output"} & set(kwargs)
    assert stat.S_IMODE(key.parent.stat().st_mode) == 0o700
    assert step == key.with_suffix(".pub")
    shown = capsys.readouterr().out
    assert "\033[1;33mAdd this public key at https://github.com/settings/ssh/new:\033[0m\n" in shown
    assert "\033[1;33mssh-ed25519 AAAA id_ed25519\033[0m\n" in shown


def test_a_reused_key_that_already_works_asks_nothing_more(tmp_path, ssh_dir, which, capsys):
    _pair(ssh_dir, "id_ed25519")
    which["gh"] = "/usr/bin/gh"
    runner = Runner(ACCEPTED)
    step, labels = _ask(tmp_path, runner, "")
    assert step == ssh_dir / "id_ed25519.pub"
    assert len(labels) == 1
    assert [argv for argv, _ in runner.calls] == [_check(ssh_dir / "id_ed25519")]
    assert "githubs-ssh-key-fingerprints" in capsys.readouterr().out


def test_a_failed_check_can_be_retried(tmp_path, capsys):
    runner = Runner(DENIED, ACCEPTED)
    step, _ = _ask(tmp_path, runner, "", "", "")
    assert step == tmp_path / ".ssh" / "id_ed25519.pub"
    assert len(runner.argvs("ssh")) == 2
    assert "Permission denied (publickey)." in capsys.readouterr().out


def test_only_the_chosen_key_passes_the_check(tmp_path, ssh_dir, capsys):
    for name in ("id_ed25519", "work"):
        _pair(ssh_dir, name)
    runner = Runner(_accepting(ssh_dir / "id_ed25519"), _accepting(ssh_dir / "work"))
    step, _ = _ask(tmp_path, runner, "work.pub", "")
    assert step == ssh_dir / "work.pub"
    assert runner.argvs("ssh") == [_check(ssh_dir / "work")] * 2
    shown = capsys.readouterr().out
    assert shown.index("accepted ~/.ssh/id_ed25519, not ~/.ssh/work") < shown.index("GitHub accepts the key.")


def test_back_returns_to_the_key_list(tmp_path, ssh_dir):
    for name in ("id_ed25519", "work"):
        _pair(ssh_dir, name)
    runner = Runner(DENIED, ACCEPTED)
    step, labels = _ask(tmp_path, runner, "", "Back", "work.pub")
    assert step == ssh_dir / "work.pub"
    assert "back" in labels[1]
    assert runner.argvs("ssh") == [_check(ssh_dir / "id_ed25519"), _check(ssh_dir / "work")]


def test_skipping_the_check_names_the_effect_on_the_overlay(tmp_path, ssh_dir, capsys):
    _pair(ssh_dir, "id_ed25519")
    _ask(tmp_path, Runner(DENIED), "", "skip")
    assert "private overlay on GitHub cannot be cloned" in capsys.readouterr().out


@pytest.mark.parametrize("stderr", ["ssh: connect to host github.com port 22: Network is unreachable", "", None])
def test_a_failed_check_can_be_skipped(tmp_path, ssh_dir, stderr):
    _pair(ssh_dir, "id_ed25519")
    step, _ = _ask(tmp_path, Runner(stderr), "", "skip")
    assert step == ssh_dir / "id_ed25519.pub"


@pytest.mark.parametrize(("gh", "answers", "uploads"), [
    (None, ("", "skip"), 0), ("/usr/bin/gh", ("", "", "skip"), 0), ("/usr/bin/gh", ("", "y", "skip"), 1),
])
def test_gh_uploads_only_after_yes(tmp_path, which, gh, answers, uploads):
    which["gh"] = gh
    runner = Runner()
    _, labels = _ask(tmp_path, runner, *answers)
    assert len(runner.argvs("gh")) == uploads
    assert any("gh" in label for label in labels) is (gh is not None)


@pytest.mark.parametrize(("code", "message", "expected"), [
    (0, "✓ Public key added to your account\n", ["id_ed25519.pub"]),
    (0, "✓ Public key already exists on your account\n", []),
    (1, "HTTP 404: needs the admin:public_key scope\n", []),
])
def test_only_a_new_key_on_github_is_reported(tmp_path, which, capsys, code, message, expected):
    which["gh"] = "/usr/bin/gh"
    uploaded = []
    t = Tooling(Logger(dry_run=False), tmp_path, run=Runner(codes={"gh": code}, gh_message=message))
    ask_key(t, ScriptedPrompts("", "y", "skip").prompts, events=KeyEvents(uploaded=uploaded.append))
    assert [key.name for key in uploaded] == expected
    assert message.strip() in capsys.readouterr().out


@pytest.mark.parametrize(("greeting", "expected"), [
    ("Hi ada-l!", "ada-l"), ("Hi ada_corp!", "ada_corp"), ("Hi ada/overlay!", None), ("Hello.", None),
])
def test_the_check_reports_the_account_of_an_accepted_key(tmp_path, ssh_dir, greeting, expected):
    _pair(ssh_dir, "id_ed25519")
    seen = []
    message = ACCEPTED.replace("Hi ada!", greeting)
    t = Tooling(Logger(dry_run=False), tmp_path, run=Runner(message))
    ask_key(t, ScriptedPrompts("").prompts, events=KeyEvents(checked=lambda key, login: seen.append((key.name, login))))
    assert seen == [("id_ed25519.pub", expected)]


def test_a_check_with_another_key_reports_no_account(tmp_path, ssh_dir):
    _pair(ssh_dir, "work")
    seen = []
    t = Tooling(Logger(dry_run=False), tmp_path, run=Runner(_accepting(ssh_dir / "id_ed25519")))
    ask_key(t, ScriptedPrompts("", "skip").prompts, events=KeyEvents(checked=lambda key, login: seen.append((key.name, login))))
    assert seen == [("work.pub", None)]


@pytest.mark.parametrize(("saved", "expected"), [
    ("work.pub", "work.pub"), ("gone.pub", "id_ed25519.pub"), (None, "id_ed25519.pub"), ("skip", None),
])
def test_enter_picks_the_saved_answer(tmp_path, ssh_dir, saved, expected):
    for name in ("id_ed25519", "work"):
        _pair(ssh_dir, name)
    t = Tooling(Logger(dry_run=False), tmp_path, run=Runner(ACCEPTED))
    picked = ask_key(t, ScriptedPrompts("").prompts, saved=saved)
    assert (picked.name if picked else None) == expected


def test_a_file_in_place_of_the_ssh_directory_returns_to_the_choice(tmp_path, capsys):
    (tmp_path / ".ssh").write_text("x")
    runner = Runner()
    step, labels = _ask(tmp_path, runner, "", "skip")
    assert step is None
    assert len(labels) == 2
    assert runner.calls == []
    assert "Could not create ~/.ssh" in capsys.readouterr().out


def test_a_failed_upload_goes_on_to_the_check(tmp_path, which, capsys):
    which["gh"] = "/usr/bin/gh"
    runner = Runner(codes={"gh": 1})
    _, labels = _ask(tmp_path, runner, "", "y", "skip")
    assert "Press Enter" in labels[-1]
    assert "by hand" in capsys.readouterr().out


@pytest.mark.parametrize(("name", "shown"), [("id_rsa", True), ("id_ed25519", False)])
def test_another_key_name_shows_the_local_conf_lines(tmp_path, ssh_dir, capsys, name, shown):
    _pair(ssh_dir, name)
    _ask(tmp_path, Runner(ACCEPTED), f"{name}.pub")
    assert (f"IdentityFile ~/.ssh/{name}" in capsys.readouterr().out) is shown


def test_a_key_name_with_a_space_is_quoted_for_the_ssh_config(tmp_path):
    lines = local_conf_lines(tmp_path / ".ssh" / "work key.pub")
    assert lines == 'Host github.com\n    IdentityFile "~/.ssh/work key"'


def test_a_missing_ssh_keygen_returns_to_the_choice(tmp_path):
    step, _ = _ask(tmp_path, Runner(codes={"ssh-keygen": 127}), "", "skip")
    assert step is None


def test_a_loose_ssh_directory_is_kept_as_it_is(tmp_path, ssh_dir):
    ssh_dir.chmod(0o755)
    _ask(tmp_path, Runner(ACCEPTED), "create", "")
    assert stat.S_IMODE(ssh_dir.stat().st_mode) == 0o755
