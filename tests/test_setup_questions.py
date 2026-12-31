import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from cli_support import ScriptedPrompts
from dotfiles_setup import overlay
from dotfiles_setup.github_profile import Account
from dotfiles_setup.identity import Identity, Signing
from dotfiles_setup.log import Logger
from dotfiles_setup.setup_questions import (
    Access,
    ask_identity,
    ask_overlay,
    ask_preset,
    ask_remote_control,
    ask_secrets,
    ask_signing,
)
from dotfiles_setup.tooling import Tooling

LOGGER = Logger(dry_run=False)
REPO = "git@github.com:ada/overlay.git"


class Git:
    """Records each clone, exits with the next code and creates the directory when that is 0."""

    def __init__(self, *codes, stderr=None):
        self.calls = []
        self.ssh_commands = []
        self.codes = list(codes)
        self.stderr = stderr

    def __call__(self, argv, **kwargs):
        self.calls.append(argv)
        self.ssh_commands.append((kwargs.get("env") or {}).get("GIT_SSH_COMMAND"))
        code = self.codes.pop(0)
        if code == 0:
            Path(argv[-1]).mkdir()
        stderr = self.stderr if self.stderr is not None else "" if code == 0 else "fatal: no such repo"
        return SimpleNamespace(returncode=code, stdout="", stderr=stderr)


@pytest.fixture
def config(tmp_path):
    return tmp_path / ".gitconfig.local"


def _presets(directory, *names):
    directory.mkdir()
    for name in names:
        (directory / f"{name}.json").write_text(json.dumps({"description": f"The {name} machine"}))
    return directory


def _no_change(_key):
    raise AssertionError("the key step was not expected")


def _access(home, git, key, *answers, change_key=_no_change):
    scripted = ScriptedPrompts(*answers)
    return ask_overlay(Tooling(LOGGER, home, run=git), scripted.prompts, key, change_key), scripted.labels


def _overlay(home, git, *answers):
    access, labels = _access(home, git, None, *answers)
    return access.overlay_root, labels


@pytest.mark.parametrize(("names", "saved", "expected"), [
    (("homelab", "personal", "work"), "work", "work"),
    (("homelab", "personal", "work"), "gone", "personal"),
    (("homelab", "personal", "work"), None, "personal"),
    (("work", "homelab"), None, "homelab"),
])
def test_preset_default(tmp_path, capsys, names, saved, expected):
    directory = _presets(tmp_path / "presets", *names)
    assert ask_preset(ScriptedPrompts("").prompts, LOGGER, directory, saved) == expected
    assert "homelab - The homelab machine" in capsys.readouterr().out


def test_an_existing_overlay_asks_nothing(tmp_path, capsys):
    root = overlay.DEFAULT_OVERLAY_ROOT
    root.mkdir()
    assert _overlay(tmp_path, Git()) == (root, [])
    assert str(root) in capsys.readouterr().out


def test_enter_means_no_overlay(tmp_path):
    git = Git()
    assert _overlay(tmp_path, git, "")[0] is None
    assert git.calls == []


@pytest.mark.parametrize("override", [True, False])
def test_the_overlay_is_cloned_where_dfctl_looks_for_it(tmp_path, monkeypatch, override):
    dest = tmp_path / "elsewhere" if override else overlay.DEFAULT_OVERLAY_ROOT
    if override:
        monkeypatch.setenv(overlay.OVERLAY_ROOT_VARIABLE, str(dest))
    git = Git(0)
    assert _overlay(tmp_path, git, REPO)[0] == dest
    assert git.calls == [["git", "clone", REPO, str(dest)]]
    assert overlay.find_overlay_root() == dest


def test_the_clone_uses_the_chosen_key(tmp_path):
    git, key = Git(0), tmp_path / "my keys" / "work.pub"
    _access(tmp_path, git, key, REPO)
    options = "-o IdentitiesOnly=yes -o IdentityAgent=none -o ControlPath=none -o FingerprintHash=sha256"
    assert git.calls == [["git", "clone", REPO, str(overlay.DEFAULT_OVERLAY_ROOT)]]
    assert git.ssh_commands == [f"ssh -v {options} -i '{tmp_path}/my keys/work'"]


@pytest.mark.parametrize(("used", "warns"), [("id_ed25519", True), ("work", False)])
def test_a_clone_with_another_key_says_so(tmp_path, capsys, used, warns):
    key = tmp_path / ".ssh" / "work.pub"
    git = Git(0, stderr=f"debug1: Server accepts key: {tmp_path}/.ssh/{used} ED25519 SHA256:x explicit")
    access, _ = _access(tmp_path, git, key, REPO)
    assert access == Access(key, overlay.DEFAULT_OVERLAY_ROOT)
    assert ("used ~/.ssh/id_ed25519, not ~/.ssh/work" in capsys.readouterr().out) is warns


def test_the_overlay_question_says_what_it_takes(tmp_path, capsys):
    _, labels = _overlay(tmp_path, Git(), "")
    out = capsys.readouterr().out
    for example in ("git@github.com:you/dotfiles-overlay.git", "https://", "~/dotfiles-overlay"):
        assert example in out
    assert "Git address or folder" in labels[0]


def test_a_folder_in_the_home_directory_is_found(tmp_path):
    git = Git(0)
    _overlay(tmp_path, git, "~/my overlay")
    assert git.calls[0][2] == f"{tmp_path}/my overlay"


def test_a_failed_clone_asks_again(tmp_path, capsys):
    assert _overlay(tmp_path, Git(128), REPO, "")[0] is None
    assert "fatal: no such repo" in capsys.readouterr().out


def test_a_failed_clone_shows_no_ssh_debug_lines(tmp_path, capsys):
    noise = (
        "OpenSSH_10.2p1", "debug1: Connecting\r", "Authenticated to github.com", "Transferred: sent 1",
        "Bytes per second: sent 1",
    )
    git = Git(128, stderr="\n".join((*noise, "fatal: no such repo")))
    key = tmp_path / ".ssh" / "work.pub"
    assert _access(tmp_path, git, key, REPO, "")[0] == Access(key, None)
    shown = capsys.readouterr().out
    assert "fatal: no such repo" in shown
    assert not [line for line in noise if line.strip() in shown]


REFUSED = "git@github.com: Permission denied (publickey).\r\nfatal: Could not read from remote repository."


@pytest.mark.parametrize("answer", ["", "y"])
def test_a_refused_key_can_be_changed_and_the_address_is_tried_again(tmp_path, capsys, answer):
    old, new = tmp_path / "old.pub", tmp_path / "new.pub"
    git, changed = Git(128, 0, stderr=REFUSED), []

    def change_key(key):
        changed.append(key)
        return new

    access, labels = _access(tmp_path, git, old, REPO, answer, change_key=change_key)
    assert access == Access(new, overlay.DEFAULT_OVERLAY_ROOT)
    assert changed == [old]
    assert [argv[2] for argv in git.calls] == [REPO, REPO]
    assert f"{tmp_path}/new" in git.ssh_commands[1]
    assert "SSH key" in labels[1]
    assert "refused the SSH key" in capsys.readouterr().out


def test_skipping_the_key_after_a_refusal_clones_without_a_chosen_key(tmp_path):
    git = Git(128, 0, stderr=REFUSED)
    access, _ = _access(tmp_path, git, tmp_path / "old.pub", REPO, "", change_key=lambda _key: None)
    assert access == Access(None, overlay.DEFAULT_OVERLAY_ROOT)
    assert "old" not in (git.ssh_commands[1] or "")


def test_a_refused_key_can_be_kept(tmp_path):
    key = tmp_path / "old.pub"
    access, labels = _access(tmp_path, Git(128, stderr=REFUSED), key, REPO, "n", "")
    assert access == Access(key, None)
    assert "Git address" in labels[2]


NOT_FOUND = "ERROR: Repository not found.\r\nfatal: Could not read from remote repository."


def test_a_key_of_another_account_can_be_changed(tmp_path, capsys):
    old, new = tmp_path / "old.pub", tmp_path / "new.pub"
    git = Git(128, 0, stderr=NOT_FOUND)
    access, labels = _access(tmp_path, git, old, REPO, "y", change_key=lambda key: new)
    assert access == Access(new, overlay.DEFAULT_OVERLAY_ROOT)
    assert [argv[2] for argv in git.calls] == [REPO, REPO]
    assert f"{tmp_path}/new" in git.ssh_commands[1]
    assert "SSH key" in labels[1]
    out = capsys.readouterr().out
    assert "account" in out
    assert "refused the SSH key" not in out


def test_enter_after_a_missing_repo_asks_for_the_address(tmp_path):
    key = tmp_path / "old.pub"
    access, labels = _access(tmp_path, Git(128, stderr=NOT_FOUND), key, REPO, "", "")
    assert access == Access(key, None)
    assert "Git address" in labels[2]


def test_a_missing_repo_over_https_offers_no_key(tmp_path):
    address = "https://github.com/ada/overlay"
    git = Git(128, stderr=f"remote: Repository not found.\nfatal: repository '{address}/' not found")
    _, labels = _access(tmp_path, git, tmp_path / "old.pub", address, "")
    assert all("Git address" in label for label in labels)


@pytest.mark.parametrize("address", [
    "github.com/a/b?token=tok3n", "git@github.com:a/b?token=tok3n", "work:a/b#tok3n", "//github.com/a/b?tok3n",
    "--upload-pack=x", "https://tok3n@github.com/a/b", "https://u:tok3n@github.com/a/b",
    "HTTPS://tok3n@github.com/a/b", "ssh://git:tok3n@github.com/a/b", "https://tok3n@[bad/a",
    "https://u:tok3n/x@github.com/a/b", "ftp://tok3n@host/a", "ssh://git:tok3n/x@github.com/a/b",
    "https::https://u:tok3n@github.com/a/b", "git:tok3n@github.com:a/b", "https://github.com/a/b?token=tok3n",
    "https://github.com/a/b#tok3n", '"https://tok3n@github.com/a/b"', "'https://tok3n@github.com/a/b'",
    "git clone https://tok3n@github.com/a/b", "url=https://u:tok3n@github.com/a/b", "<https://tok3n@github.com/a/b>",
    '"ssh://git:tok3n@github.com/a/b"', "git clone git:tok3n@github.com:a/b",
    "https//tok3n@github.com/a/b", "//tok3n@github.com/a", "git clone tok3n@github.com/a", "git clone git@tok3n:a/b",
])
def test_an_unsafe_address_reaches_no_command_and_no_log(tmp_path, capsys, syslog_lines, address):
    git = Git()
    assert _overlay(tmp_path, git, address, "")[0] is None
    captured = capsys.readouterr()
    assert git.calls == []
    assert "tok3n" not in captured.out + captured.err + repr(syslog_lines)


@pytest.mark.parametrize("address", [
    REPO, "ssh://git@github.com/a/b", "ssh://git@host:22/a/b", "https://github.com/a/b", "/srv/overlay",
    "work:ada/overlay", "https://host:8443/a/b", "/srv/a:b/c@d",
    "git+ssh://git@host/a/b", "ssh+git://git@host/a", "ssh://host:22/a@b", "git@[::1]:a/b", "file:///srv/me@x/c#/o",
    "../me@x/overlay", "/srv/c#/o?", "./c#/o",
])
def test_an_ordinary_address_is_cloned(tmp_path, address):
    git = Git(0)
    _overlay(tmp_path, git, address)
    assert git.calls[0][2] == address


def test_identity_defaults_come_from_the_current_file(tmp_path, config):
    config.write_text("[user]\n\tname = Ada\n\temail = ada@example.com\n")
    t = Tooling(LOGGER, tmp_path)
    assert ask_identity(t, ScriptedPrompts("", "").prompts, config) == Identity("Ada", "ada@example.com")


@pytest.mark.parametrize(("content", "expected"), [
    ("", Identity("Ada L", "ada@hub.example")),
    ("[user]\n\tname = Ada\n", Identity("Ada", "ada@hub.example")),
    ("[user]\n\temail = ada@example.com\n", Identity("Ada L", "ada@example.com")),
])
def test_identity_defaults_come_from_github_where_the_file_has_none(tmp_path, config, content, expected):
    config.write_text(content)
    t = Tooling(LOGGER, tmp_path, fetch=lambda _url: '{"id": 42, "name": "Ada L", "email": "ada@hub.example"}')
    scripted = ScriptedPrompts("", "")
    assert ask_identity(t, scripted.prompts, config, Account("ada")) == expected
    assert scripted.labels == [f"Git name [{expected.name}]: ", f"Git email [{expected.email}]: "]


def test_a_complete_file_needs_no_github_lookup(tmp_path, config):
    config.write_text("[user]\n\tname = Ada\n\temail = ada@example.com\n")
    urls = []
    ask_identity(Tooling(LOGGER, tmp_path, fetch=urls.append), ScriptedPrompts("", "").prompts, config, Account("ada"))
    assert urls == []


@pytest.mark.parametrize("answers", [("Ada", ""), ("", "ada@example.com")])
def test_a_blank_answer_gives_no_identity(tmp_path, config, answers):
    assert ask_identity(Tooling(LOGGER, tmp_path), ScriptedPrompts(*answers).prompts, config) is None


SAME, OTHER = "~/.ssh/id_ed25519.pub", "ABC123"
SIGNS = "[user]\n\tsigningkey = {}\n[commit]\n\tgpgsign = true\n"
SIGNS_BY_EMAIL = "[gpg]\n\tformat = openpgp\n[commit]\n\tgpgsign = true\n"
TAGS_ONLY = "[commit]\n\tgpgsign = false\n[tag]\n\tgpgsign = true\n"


@pytest.mark.parametrize(("content", "has_key", "answers", "expected"), [
    ("", False, (), Signing.OFF),
    (SIGNS.format(OTHER), False, (), Signing.KEEP),
    (SIGNS_BY_EMAIL, False, (), Signing.KEEP),
    (TAGS_ONLY, False, (), Signing.KEEP),
    (TAGS_ONLY, True, ("",), Signing.KEEP),
    (TAGS_ONLY, True, ("y",), "key"),
    (TAGS_ONLY + f"[user]\n\tsigningkey = {SAME}\n", True, ("",), Signing.KEEP),
    (TAGS_ONLY + f"[user]\n\tsigningkey = {SAME}\n", True, ("y",), "key"),
    ('[gpg "ssh"]\n\tdefaultKeyCommand = ssh-add -L\n', False, (), Signing.KEEP),
    ("[gpg]\n\tformat = openpgp\n", False, (), Signing.KEEP),
    ("[gpg]\n\tformat = x509\n", True, ("",), Signing.KEEP),
    ("[gpg]\n\tformat = ssh\n", False, (), Signing.OFF),
    ("[gpg]\n\tformat = openpgp\n[commit]\n\tgpgsign = false\n", False, (), Signing.KEEP),
    (SIGNS_BY_EMAIL, True, ("",), Signing.KEEP),
    (f"[user]\n\tsigningkey = {SAME}\n[tag]\n\tgpgsign = true\n", True, ("",), Signing.KEEP),
    (SIGNS_BY_EMAIL, True, ("y",), "key"),
    ("", True, ("",), "key"),
    ("", True, ("n",), Signing.OFF),
    (SIGNS.format(SAME), True, ("",), Signing.KEEP),
    (SIGNS.format("~/.ssh/id_ed25519"), True, ("",), Signing.KEEP),
    (SIGNS.format(SAME) + "[gpg]\n\tformat = ssh\n", True, ("",), Signing.KEEP),
    (SIGNS.format(SAME) + "[gpg]\n\tformat = openpgp\n", True, ("",), "key"),
    (f"[user]\n\tsigningkey = {SAME}\n", True, ("",), Signing.KEEP),
    (f"[user]\n\tsigningkey = {SAME}\n", True, ("n",), Signing.OFF),
    (f"[user]\n\tsigningkey = {SAME}\n[tag]\n\tgpgsign = false\n", True, ("",), Signing.KEEP),
    (f"[user]\n\tsigningkey = {SAME}\n[tag]\n\tgpgsign = true\n", True, ("y",), Signing.KEEP),
    (f"[user]\n\tsigningkey = {SAME}\n[tag]\n\tgpgsign = true\n", True, ("n",), Signing.COMMITS_OFF),
    (TAGS_ONLY + f"[user]\n\tsigningkey = {SAME}\n", True, ("n",), Signing.KEEP),
    (SIGNS.format(SAME) + "[tag]\n\tgpgsign = true\n", True, ("n",), Signing.OFF),
    ("[tag]\n\tgpgsign = true\n", True, ("n",), Signing.KEEP),
    ("[tag]\n\tgpgsign = true\n", False, (), Signing.KEEP),
    (f"[user]\n\tsigningkey = {SAME}\n[commit]\n\tgpgsign = false\n", True, ("y",), "key"),
    (SIGNS.format(SAME), True, ("n",), Signing.OFF),
    (SIGNS.format(OTHER), True, ("",), Signing.KEEP),
    (SIGNS.format(OTHER), True, ("y",), "key"),
    ("[commit]\n\tgpgsign = no\n", False, (), Signing.KEEP),
    ("[commit]\n\tgpgsign = no\n", True, ("",), Signing.KEEP),
    ("[commit]\n\tgpgsign = no\n", True, ("y",), "key"),
], ids=str)
def test_signing(tmp_path, config, content, has_key, answers, expected):
    config.write_text(content)
    key = tmp_path / ".ssh" / "id_ed25519.pub"
    scripted = ScriptedPrompts(*answers)
    result = ask_signing(Tooling(LOGGER, tmp_path), scripted.prompts, config, key if has_key else None)
    assert result == (key if expected == "key" else expected)
    assert len(scripted.labels) == len(answers)


@pytest.mark.parametrize(("saved", "installed", "expected"), [
    (True, False, True), (False, True, False), (None, True, True), (None, False, False),
])
def test_remote_control_default(saved, installed, expected):
    assert ask_remote_control(ScriptedPrompts("").prompts, saved, installed) is expected


@pytest.mark.parametrize(("content", "answers", "expected"), [
    ("", ("", ""), ()),
    ("", ("t0ken", ""), (("GITHUB_TOKEN", "t0ken"),)),
    ("", ("", "k3y"), (("CLAUDE_API_KEY", "k3y"),)),
    ("GITHUB_TOKEN=old\n", ("", ""), ()),
    ("GITHUB_TOKEN=old\n", ("t0ken", "", ""), ()),
    ("GITHUB_TOKEN=old\n", ("t0ken", "y", ""), (("GITHUB_TOKEN", "t0ken"),)),
])
def test_secrets_skip_keep_and_replace(tmp_path, content, answers, expected):
    path = tmp_path / "secrets.env"
    path.write_text(content)
    scripted = ScriptedPrompts(*answers)
    assert ask_secrets(scripted.prompts, LOGGER, path) == expected
    assert ("Enter keeps the saved value" in scripted.labels[0]) is bool(content)


def test_an_invalid_secret_is_asked_again_and_never_shown(tmp_path, capsys, syslog_lines):
    scripted = ScriptedPrompts("bad$value", "g00d", "")
    assert ask_secrets(scripted.prompts, LOGGER, tmp_path / "secrets.env") == (("GITHUB_TOKEN", "g00d"),)
    captured = capsys.readouterr()
    shown = captured.out + captured.err + repr(syslog_lines) + repr(scripted.labels)
    assert "bad$value" not in shown
    assert "g00d" not in shown
    assert "letters, digits" in captured.out


def test_the_gh_warning_comes_before_the_token_question(tmp_path, capsys):
    ask_secrets(ScriptedPrompts("", "").prompts, LOGGER, tmp_path / "secrets.env")
    assert "gh uses a saved GITHUB_TOKEN" in capsys.readouterr().out
