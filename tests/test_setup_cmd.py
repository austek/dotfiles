import argparse
import json
import os
import signal
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

import pytest
from cli_support import ScriptedPrompts
from dotfiles_setup import overlay, state
from dotfiles_setup.env import Env
from dotfiles_setup.identity import Signing
from dotfiles_setup.setup_answers import SavedAnswers, load_answers
from dotfiles_setup.setup_cmd import Answers, run_apply, run_setup

TOKEN = "t0ken-value"
REPO = "git@github.com:ada/overlay.git"
KEY_STEPS = ("", "", "")
IDENTITY_STEPS = ("Ada", "ada@example.com", "")
NO_SECRETS = ("", "")
FRESH = (*KEY_STEPS, "", TOKEN, "", *IDENTITY_STEPS, "")
ANSWERS = Answers(
    preset="personal", public_key=None, overlay_root=None, identity=None,
    signing=Signing.KEEP, remote_control=False, secrets=(("GITHUB_TOKEN", TOKEN),),
)


def _result(code=0, stderr=""):
    return SimpleNamespace(returncode=code, stdout="", stderr=stderr)


@dataclass
class Machine:
    """Runs `git config` for real, fakes the other commands, and copies the saved files when `apply` starts."""

    root: Path
    apply_code: int = 0
    calls: list = field(default_factory=list)
    at_apply: dict = field(default_factory=dict)
    clone_errors: list = field(default_factory=list)
    trusts_host: bool = False
    profile: str | None = None
    tokens: list = field(default_factory=list)
    applied: int = 0

    @property
    def home(self):
        return self.root / "home"

    @property
    def gitconfig(self):
        return self.home / ".gitconfig.local"

    @property
    def secrets(self):
        return self.home / ".config/dotfiles/secrets.env"

    @property
    def rollback_log(self):
        return self.home / ".dotfiles-setup-rollback.log"

    @property
    def applies(self):
        return [argv for argv in self.calls if argv[0] == sys.executable]

    def env(self, euid=1000):
        return Env(
            run=self, home=self.home, dotfiles_dir=self.root / "dotfiles", state_dir=self.root / "state",
            euid=lambda: euid,
        )

    def save_state(self, preset, *, remote_control):
        """Records a successful apply, as `apply` does."""
        self.applied += 1
        state.save_state(state.MachineState(
            preset_name=preset, backend="apt", package_file="x", applied_package_names=(), overlay_root=None,
            created_at="t0", updated_at=f"t{self.applied}", remote_control=remote_control,
        ), state.state_file(self.root / "state"))

    def files(self):
        paths = (self.gitconfig, self.secrets, self.rollback_log)
        return {path: path.read_text() for path in paths if path.is_file()}

    def fetch(self, _url, token=None):
        self.tokens.append(token)
        if self.profile is None:
            raise OSError("offline")
        return self.profile

    def __call__(self, argv, **kwargs):
        self.calls.append(argv)
        match argv:
            case ["git", "config", *_]:
                return subprocess.run(argv, check=False, **kwargs)
            case ["gh", *_]:
                return _result()
            case ["git", "clone", _, dest]:
                if self.clone_errors:
                    return _result(128, self.clone_errors.pop(0))
                Path(dest).mkdir()
                return _result()
            case ["ssh-keygen", "-y", *_]:
                return SimpleNamespace(returncode=0, stdout=b"ssh-rsa AAAA server\n")
            case ["ssh-keygen", *_, private]:
                Path(private).write_text("private")
                Path(f"{private}.pub").write_text("ssh-ed25519 AAAA ada")
                return _result()
            case ["ssh", *_]:
                if self.trusts_host:
                    (self.home / ".ssh" / "known_hosts").write_text("github.com ssh-ed25519 AAAA\n")
                return _result(1, "Hi ada! You've successfully authenticated, but GitHub does not provide shell access.")
            case [sys.executable, _, "apply", "--preset", preset, remote]:
                self.at_apply = self.files()
                if self.apply_code == 0:
                    self.save_state(preset, remote_control=remote == "--remote-control")
                return _result(self.apply_code)
        raise AssertionError(f"unexpected command: {argv}")


@pytest.fixture
def machine(tmp_path, monkeypatch):
    (tmp_path / "home").mkdir()
    presets = tmp_path / "dotfiles" / "presets"
    presets.mkdir(parents=True)
    for name in ("personal", "work"):
        (presets / f"{name}.json").write_text(json.dumps({"description": f"The {name} machine"}))
    monkeypatch.setattr("dotfiles_setup.foothold.is_installed", lambda: False)
    monkeypatch.setattr("dotfiles_setup.setup_ssh.shutil.which", lambda name: None)
    result = Machine(tmp_path)
    monkeypatch.setattr("dotfiles_setup.tooling.fetch_https", result.fetch)
    return result


def _setup(machine, *answers, interactive=True, euid=1000):
    scripted = ScriptedPrompts(*answers)
    args = argparse.Namespace(dry_run=False, verbosity=0)
    code = run_setup(args, machine.env(euid), scripted.prompts, interactive=interactive)
    return code, scripted.labels


def _overlay_with_identity():
    path = overlay.DEFAULT_OVERLAY_ROOT / "git" / "gitconfig.local"
    path.parent.mkdir(parents=True)
    path.write_text("[user]\n\tname = Ada\n")


def test_without_a_terminal_it_asks_nothing(machine):
    assert _setup(machine, interactive=False) == (2, [])
    assert machine.calls == []


def test_a_linked_worktree_is_refused_before_any_question(machine, capsys):
    (machine.root / "dotfiles" / ".git").write_text("gitdir: elsewhere")
    assert _setup(machine) == (1, [])
    assert "linked worktree" in capsys.readouterr().err


def test_root_is_refused_before_any_question(machine):
    assert _setup(machine, euid=0) == (1, [])
    assert machine.calls == []


@pytest.mark.parametrize(("remote", "flag"), [("", "--no-remote-control"), ("y", "--remote-control")])
def test_accepted_answers_reach_the_files_and_apply(machine, remote, flag):
    code, _ = _setup(machine, "work", *KEY_STEPS[1:], "", TOKEN, "", *IDENTITY_STEPS, remote, "y")
    assert code == 0
    assert "email = ada@example.com" in machine.at_apply[machine.gitconfig]
    assert "id_ed25519.pub" in machine.at_apply[machine.gitconfig]
    assert machine.at_apply[machine.secrets] == f"GITHUB_TOKEN={TOKEN}\n"
    dfctl = str(machine.root / "dotfiles" / "bin" / "dfctl")
    assert machine.applies == [[sys.executable, dfctl, "apply", "--preset", "work", flag]]


def test_the_summary_names_every_answer_but_no_secret_value(machine, capsys):
    _setup(machine, *FRESH, "")
    out = capsys.readouterr().out
    summary = out[out.index("Summary"):]
    for expected in ("personal", "~/.ssh/id_ed25519.pub", "Ada <ada@example.com>", "GITHUB_TOKEN"):
        assert expected in summary
    assert TOKEN not in out


def test_enter_at_the_summary_writes_nothing(machine):
    assert _setup(machine, *FRESH, "")[0] == 6
    assert machine.files() == {}
    assert machine.applies == []


def test_a_decline_lists_the_created_key_and_cloned_overlay(machine, capsys):
    assert _setup(machine, *KEY_STEPS, REPO, *NO_SECRETS, *IDENTITY_STEPS, "", "n")[0] == 6
    out = capsys.readouterr().out
    listed = out[out.index("already changed"):]
    assert "~/.ssh/id_ed25519" in listed
    assert str(overlay.DEFAULT_OVERLAY_ROOT) in listed
    assert "again is safe" in listed


def test_a_decline_lists_a_created_public_file(machine, capsys):
    ssh = machine.home / ".ssh"
    ssh.mkdir()
    (ssh / "server.pem").write_text("-----BEGIN RSA PRIVATE KEY-----\n")
    _setup(machine, "", "server.pem", "", *NO_SECRETS, *IDENTITY_STEPS, "", "n")
    out = capsys.readouterr().out
    assert "~/.ssh/server.pem.pub" in out[out.index("already changed"):]


@pytest.mark.parametrize("stop", ["n", KeyboardInterrupt()])
def test_a_stop_lists_a_key_uploaded_to_github(machine, monkeypatch, capsys, stop):
    monkeypatch.setattr("dotfiles_setup.setup_ssh.shutil.which", lambda name: "/usr/bin/gh")
    _setup(machine, "", "", "y", "", "", *NO_SECRETS, *IDENTITY_STEPS, "", stop)
    out = capsys.readouterr().out
    assert "~/.ssh/id_ed25519.pub on GitHub" in out[out.index("already changed"):]


@pytest.mark.parametrize("content", [
    "[include]\n\tpath = work\n", '[includeIf "gitdir:~/work/"]\n\tpath = work\n',
])
def test_a_git_file_with_includes_is_left_unchanged(machine, capsys, content):
    machine.gitconfig.write_text(content)
    code, labels = _setup(machine, *KEY_STEPS, "", "", "", "", "y")
    assert code == 0
    assert not [label for label in labels if "Git name" in label or "email" in label or "Sign" in label]
    assert machine.gitconfig.read_text() == content
    out = capsys.readouterr().out
    assert "includes other files" in out
    assert "Git identity: unchanged" in out


@pytest.mark.parametrize(("content", "message"), [
    ("[user\n\tname = Ada\n", "bad config line 1"),
    ("[commit]\n\tgpgsign = maybe\n", "bad boolean config value"),
    ("[tag]\n\tgpgsign = maybe\n", "bad boolean config value"),
])
def test_a_git_file_that_git_cannot_read_is_left_unchanged(machine, capsys, content, message):
    machine.gitconfig.write_text(content)
    code, labels = _setup(machine, *KEY_STEPS, "", *NO_SECRETS, "", "y")
    assert code == 0
    assert not [label for label in labels if "Git name" in label or "Sign" in label]
    assert machine.gitconfig.read_text() == content
    out = capsys.readouterr().out
    assert message in out
    assert "Git identity: unchanged" in out


def test_a_file_system_error_stops_without_a_traceback(machine, monkeypatch, capsys):
    monkeypatch.setattr("dotfiles_setup.setup_cmd.ask_overlay", _raise_os_error)
    assert _setup(machine, *KEY_STEPS)[0] == 1
    captured = capsys.readouterr()
    assert "disk full" in captured.err
    assert "again is safe" in captured.out


def test_an_apply_that_cannot_start_reports_the_saved_files(machine, monkeypatch, capsys):
    monkeypatch.setattr("dotfiles_setup.setup_cmd.run_apply", _raise_os_error)
    assert _setup(machine, *FRESH, "y")[0] == 1
    captured = capsys.readouterr()
    assert "disk full" in captured.err
    assert "secrets.env" in captured.out
    assert "apply did not finish" in captured.out


def _add_key(machine, name):
    ssh = machine.home / ".ssh"
    ssh.mkdir(exist_ok=True)
    (ssh / name).write_text("private")
    (ssh / f"{name}.pub").write_text("ssh-rsa AAAA ada")


def test_the_next_run_after_a_declined_apply_offers_the_same_preset_and_key(machine):
    for name in ("id_ed25519", "work"):
        _add_key(machine, name)
    machine.apply_code = 6
    _setup(machine, "work", "work.pub", "", *NO_SECRETS, *IDENTITY_STEPS, "", "y")
    _, labels = _setup(machine, *[""] * 9, "y")
    assert "[work]" in labels[0]
    assert "[work.pub]" in labels[1]
    assert machine.applies[1] == machine.applies[0]


def test_a_skipped_key_stays_skipped(machine):
    _setup(machine, "", "skip", "", *NO_SECRETS, *IDENTITY_STEPS[:2], "", "y")
    code, labels = _setup(machine, *[""] * 8, "y")
    assert code == 0
    assert "[skip]" in labels[1]
    assert not (machine.home / ".ssh").exists()


@pytest.mark.parametrize("setup_code", [0, 6])
def test_a_later_direct_apply_beats_the_answers_of_an_earlier_setup(machine, setup_code):
    machine.apply_code = setup_code
    _setup(machine, "work", *KEY_STEPS[1:], "", *NO_SECRETS, *IDENTITY_STEPS, "y", "y")
    machine.save_state("personal", remote_control=False)
    _, labels = _setup(machine, *[""] * 9, "n")
    assert "[personal]" in labels[0]
    assert [label for label in labels if "Remote Control" in label and "[y/N]" in label]


@pytest.mark.parametrize("applied_before", [True, False])
def test_the_remote_control_answer_survives_a_declined_apply(machine, applied_before):
    if applied_before:
        machine.save_state("personal", remote_control=False)
    machine.apply_code = 6
    _setup(machine, *FRESH[:-1], "y", "y")
    _, labels = _setup(machine, *[""] * 9, "n")
    assert [label for label in labels if "Remote Control" in label and "[Y/n]" in label]


def test_a_decline_at_the_summary_saves_no_answers(machine):
    _setup(machine, *FRESH, "n")
    assert load_answers(machine.root / "state", None) == SavedAnswers()


def test_a_stop_lists_a_changed_known_hosts_file(machine, monkeypatch, capsys):
    _add_key(machine, "id_ed25519")
    machine.trusts_host = True
    _setup(machine, "", "", "", *NO_SECRETS, *IDENTITY_STEPS, "", "n")
    out = capsys.readouterr().out
    assert "~/.ssh/known_hosts" in out[out.index("already changed"):]


@pytest.fixture
def no_hang():
    """Fails a blocked test. The error is no OSError, because the code under test handles those."""
    def fail(*_):
        raise AssertionError("the wizard waits for the pipe")

    previous = signal.signal(signal.SIGALRM, fail)
    signal.alarm(10)
    yield
    signal.alarm(0)
    signal.signal(signal.SIGALRM, previous)


@pytest.mark.usefixtures("no_hang")
def test_a_known_hosts_pipe_does_not_block_the_wizard(machine):
    (machine.home / ".ssh").mkdir()
    os.mkfifo(machine.home / ".ssh" / "known_hosts")
    assert _setup(machine, "", "skip", "", "", "", "", "", "", "n")[0] == 6


@pytest.mark.parametrize("signing", [
    "[commit]\n\tgpgsign = no\n",
    "[user]\n\tsigningkey = ~/.ssh/id_ed25519.pub\n[tag]\n\tgpgsign = false\n",
    "[user]\n\tsigningkey = ~/.ssh/id_ed25519\n[commit]\n\tgpgsign = yes\n[tag]\n\tgpgsign = off\n",
])
def test_enter_everywhere_leaves_the_git_file_unchanged(machine, capsys, signing):
    _add_key(machine, "id_ed25519")
    content = f"[user]\n\tname = Ada\n\temail = ada@example.com\n{signing}"
    machine.gitconfig.write_text(content)
    assert _setup(machine, *[""] * 9, "y")[0] == 0
    assert machine.gitconfig.read_text() == content
    assert "Git signing: unchanged" in capsys.readouterr().out


def test_no_at_signing_turns_off_commits_that_the_shared_config_signs(machine, capsys):
    _add_key(machine, "id_ed25519")
    content = (
        "[user]\n\tname = Ada\n\temail = ada@example.com\n\tsigningkey = ~/.ssh/id_ed25519.pub\n"
        "[tag]\n\tgpgsign = true\n"
    )
    machine.gitconfig.write_text(content)
    code, labels = _setup(machine, *[""] * 7, "n", "", "y")
    assert code == 0
    assert [label for label in labels if "Sign commits" in label and "[Y/n]" in label]
    assert machine.gitconfig.read_text() == f"{content}[commit]\n\tgpgsign = false\n"
    assert "Git signing: commits off, tags stay signed" in capsys.readouterr().out


@pytest.mark.parametrize(("answer", "expected"), [
    ("y", "commits and tags, with ~/.ssh/id_ed25519.pub"), ("n", "off for commits and tags"),
])
def test_the_summary_names_the_change_to_commits_and_tags(machine, capsys, answer, expected):
    _setup(machine, *KEY_STEPS, "", *NO_SECRETS, *IDENTITY_STEPS[:2], answer, "", "n")
    assert f"Git signing: {expected}\n" in capsys.readouterr().out


@pytest.mark.parametrize(("answer", "sent"), [(TOKEN, TOKEN), ("", None)])
def test_a_new_token_reads_the_github_profile(machine, answer, sent):
    machine.profile = '{"id": 42, "name": "Ada L", "email": "ada@hub.example"}'
    _, labels = _setup(machine, *KEY_STEPS, "", answer, *[""] * 5, "n")
    assert machine.tokens == [sent]
    assert "Git email [ada@hub.example]: " in labels


def test_enter_accepts_the_identity_of_the_github_account(machine):
    machine.profile = '{"id": 42, "name": "Ada L", "email": null}'
    code, labels = _setup(machine, *KEY_STEPS, *[""] * 7, "y")
    assert code == 0
    assert "Git email [42+ada@users.noreply.github.com]: " in labels
    saved = machine.at_apply[machine.gitconfig]
    assert "name = Ada L" in saved
    assert "email = 42+ada@users.noreply.github.com" in saved


def test_a_skipped_key_suggests_no_identity(machine):
    machine.profile = '{"id": 42, "name": "Ada L", "email": null}'
    _, labels = _setup(machine, "", "skip", *[""] * 6, "n")
    assert "Git name: " in labels
    assert "Git email: " in labels


def test_a_refused_clone_leads_back_to_the_key_step(machine):
    for name in ("id_ed25519", "work"):
        _add_key(machine, name)
    machine.clone_errors = ["git@github.com: Permission denied (publickey)."]
    _, labels = _setup(machine, "", "", REPO, "", "work.pub", *NO_SECRETS, *IDENTITY_STEPS, "", "y")
    assert "[id_ed25519.pub]" in labels[4]
    assert "work.pub" in machine.at_apply[machine.gitconfig]
    assert overlay.DEFAULT_OVERLAY_ROOT.is_dir()


def test_a_stop_before_any_change_says_so(machine, capsys):
    assert _setup(machine, "", "skip", "", "", "", "", "", "", "n")[0] == 6
    out = capsys.readouterr().out
    assert "Nothing changed" in out
    assert "again is safe" in out


@pytest.mark.parametrize("linked", [True, False])
def test_the_summary_warns_when_the_overlay_replaces_a_git_file(machine, capsys, linked):
    _overlay_with_identity()
    if linked:
        machine.gitconfig.symlink_to(overlay.DEFAULT_OVERLAY_ROOT / "git" / "gitconfig.local")
    else:
        machine.gitconfig.write_text("[user]\n\tname = Ada\n")
    _setup(machine, *KEY_STEPS, *NO_SECRETS, "", "n")
    out = capsys.readouterr().out
    assert ("apply replaces your ~/.gitconfig.local" in out) is not linked
    assert ("~/.gitconfig.local.bak-<timestamp>" in out) is not linked


def test_an_overlay_identity_skips_name_email_and_signing(machine, capsys):
    _overlay_with_identity()
    code, labels = _setup(machine, *KEY_STEPS, "", "", "", "y")
    assert code == 0
    assert not [label for label in labels if "email" in label or "Sign" in label]
    assert not machine.gitconfig.exists()
    assert "Git identity: from the overlay\n" in capsys.readouterr().out


@pytest.mark.parametrize(("content", "expected"), [
    (None, "apply will ask for the identity"), ("[user]\n\tname = Ada\n", "unchanged"),
])
def test_a_blank_email_skips_signing(machine, capsys, content, expected):
    if content is not None:
        machine.gitconfig.write_text(content)
    code, labels = _setup(machine, *KEY_STEPS, "", *NO_SECRETS, "Ada", "", "", "y")
    assert code == 0
    assert not [label for label in labels if "Sign" in label]
    assert expected in capsys.readouterr().out
    assert machine.files() == ({} if content is None else {machine.gitconfig: content})


def test_a_failed_apply_returns_its_code_and_keeps_the_files(machine, capsys):
    machine.apply_code = 3
    assert _setup(machine, *FRESH, "y")[0] == 3
    out = capsys.readouterr().out
    listed = out[out.index("already changed"):]
    assert set(machine.files()) == {machine.gitconfig, machine.secrets}
    assert "~/.gitconfig.local" in listed
    assert "~/.config/dotfiles/secrets.env" in listed


def test_an_apply_ended_by_a_signal_returns_the_shell_exit_code(machine):
    machine.apply_code = -signal.SIGTERM
    assert _setup(machine, *FRESH, "y")[0] == 128 + signal.SIGTERM


@pytest.mark.parametrize("fails_first", [True, False])
def test_a_failed_apply_never_claims_that_nothing_changed(machine, capsys, fails_first):
    if not fails_first:
        _setup(machine, *FRESH, "y")
    machine.apply_code = 1
    capsys.readouterr()
    assert _setup(machine, *(FRESH if fails_first else [""] * 9), "y")[0] == 1
    out = capsys.readouterr().out
    assert "Nothing changed" not in out
    assert "apply did not finish" in out
    assert ("already changed" in out) is fails_first


def _raise_os_error(*_args):
    raise OSError("disk full")


@pytest.mark.parametrize(("name", "fake"), [
    ("write_identity", lambda *_: False),
    ("ensure_secrets_env", lambda *_: False),
    ("set_secret", _raise_os_error),
])
def test_a_failed_write_stops_before_apply(machine, monkeypatch, name, fake):
    monkeypatch.setattr(f"dotfiles_setup.setup_cmd.{name}", fake)
    assert _setup(machine, *FRESH, "y")[0] == 1
    assert machine.applies == []
    assert load_answers(machine.root / "state", None) == SavedAnswers()


@pytest.mark.parametrize(("stop", "expected"), [(KeyboardInterrupt(), 130), (EOFError(), 6)])
@pytest.mark.parametrize("before", [(), KEY_STEPS, FRESH])
def test_interrupt_and_end_of_input(machine, capsys, stop, expected, before):
    assert _setup(machine, *before, stop)[0] == expected
    out = capsys.readouterr().out
    assert "again is safe" in out
    assert ("Nothing changed" in out) is not before
    assert ("~/.ssh/id_ed25519.pub" in out.partition("already changed")[2]) is bool(before)
    assert machine.files() == {}


@pytest.mark.parametrize("apply_code", [0, 4])
def test_no_secret_reaches_a_command_a_log_or_the_screen(machine, capsys, syslog_lines, apply_code):
    machine.apply_code = apply_code
    _setup(machine, *FRESH, "y")
    captured = capsys.readouterr()
    assert TOKEN in machine.secrets.read_text()
    for shown in (machine.calls, syslog_lines, captured.out, captured.err, ANSWERS):
        assert TOKEN not in repr(shown)


def test_the_wizard_leaves_no_rollback_entries(machine):
    _setup(machine, *FRESH, "y")
    assert not machine.rollback_log.exists()


def test_a_saved_secret_survives_an_older_rollback_log(machine):
    machine.rollback_log.write_text(f"FILE_CREATED:{machine.secrets}\nSTOWED:zsh\n")
    _setup(machine, *FRESH, "y")
    assert machine.at_apply[machine.rollback_log] == "STOWED:zsh\n"


def test_kept_secrets_survive_an_older_rollback_log(machine):
    machine.secrets.parent.mkdir(parents=True)
    machine.secrets.write_text("GITHUB_TOKEN=saved\n")
    machine.rollback_log.write_text(f"FILE_CREATED:{machine.secrets}\nSTOWED:zsh\n")
    _setup(machine, *KEY_STEPS, "", *NO_SECRETS, *IDENTITY_STEPS, "", "y")
    assert machine.at_apply[machine.rollback_log] == "STOWED:zsh\n"


def test_a_second_run_with_enter_everywhere_changes_no_file(machine):
    _setup(machine, *FRESH, "y")
    before = machine.files()
    assert _setup(machine, *[""] * 9, "y")[0] == 0
    assert machine.files() == before


@pytest.mark.parametrize(("claude_key", "shown"), [("", False), ("k3y", True)])
def test_the_final_text_names_the_next_steps(machine, capsys, claude_key, shown):
    _setup(machine, *KEY_STEPS, "", TOKEN, claude_key, *IDENTITY_STEPS, "", "y")
    out = capsys.readouterr().out
    for expected in ("new terminal", "dfctl doctor", "secrets.env", "remote set-url origin", "pulls new commits"):
        assert expected in out
    assert ("--api-key-env CLAUDE_API_KEY" in out) is shown


def test_the_final_text_repeats_the_config_lines_for_another_key(machine, capsys):
    ssh = machine.home / ".ssh"
    ssh.mkdir()
    (ssh / "id_rsa").write_text("private")
    (ssh / "id_rsa.pub").write_text("ssh-rsa AAAA ada")
    _setup(machine, "", "id_rsa.pub", "", *NO_SECRETS, *IDENTITY_STEPS, "", "y")
    assert capsys.readouterr().out.count("IdentityFile ~/.ssh/id_rsa") == 2


def test_ctrl_c_reaches_only_the_child(tmp_path):
    script = tmp_path / "bin" / "dfctl"
    script.parent.mkdir()
    script.write_text(
        "import os, signal, sys, time\n"
        "assert signal.getsignal(signal.SIGINT) is signal.default_int_handler\n"
        "os.kill(os.getppid(), signal.SIGINT)\n"
        "time.sleep(1)\n"
        "sys.exit(7)\n"
    )
    before = signal.getsignal(signal.SIGINT)
    assert run_apply(Env(dotfiles_dir=tmp_path), ANSWERS) == 7
    assert signal.getsignal(signal.SIGINT) is before
