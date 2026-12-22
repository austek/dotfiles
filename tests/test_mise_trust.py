from types import SimpleNamespace

import pytest
from dotfiles_setup import mise_trust, tools
from dotfiles_setup.log import Logger


class Tracker:
    def __init__(self):
        self.entries = []

    def track(self, entry, *, dry_run):
        self.entries.append(entry)


class Mise:
    def __init__(self, *, status="untrusted", trust_status=0, shown=None, show_status=0):
        self.status = status
        self.trust_status = trust_status
        self.shown = shown
        self.show_status = show_status
        self.calls = []

    def __call__(self, argv, **kwargs):
        self.calls.append(list(argv))
        if "--show" in argv and self.show_status != 0:
            return SimpleNamespace(returncode=self.show_status, stdout="", stderr="mise ERROR")
        if "--show" in argv:
            folder = self.shown or argv[-1]
            return SimpleNamespace(returncode=0, stdout=f"/parent: trusted\n{folder}: {self.status}\n", stderr="")
        return SimpleNamespace(returncode=self.trust_status, stdout="", stderr="")

    def trust_calls(self):
        return [c for c in self.calls if "--show" not in c]


def tooling(home, machine, dry_run=False):
    return tools.Tooling(Logger(dry_run=dry_run, verbosity=1), home, run=machine)


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "mise.toml").write_text('[env]\nUV_NO_BUILD = "1"\n')
    return tmp_path


@pytest.fixture
def mise_on_path(monkeypatch):
    monkeypatch.setattr("dotfiles_setup.mise_trust.shutil.which", lambda name: "/usr/bin/mise")


def test_an_untrusted_config_is_pending_and_nothing_is_trusted(repo, mise_on_path):
    machine = Mise()
    assert mise_trust.pending(tooling(repo, machine), repo) == [f"trust {repo / 'mise.toml'}"]
    assert machine.trust_calls() == []


def test_a_trusted_config_is_not_pending(repo, mise_on_path):
    assert mise_trust.pending(tooling(repo, Mise(status="trusted")), repo) == []


def test_nothing_is_pending_without_a_config(tmp_path, mise_on_path):
    machine = Mise()
    assert mise_trust.pending(tooling(tmp_path, machine), tmp_path) == []
    assert machine.calls == []


def test_a_home_checkout_shown_with_a_tilde_is_pending(tmp_path, mise_on_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    checkout = tmp_path / ".dotfiles"
    checkout.mkdir()
    (checkout / "mise.toml").write_text("[env]\n")
    machine = Mise(shown="~/.dotfiles")
    assert mise_trust.pending(tooling(tmp_path, machine), checkout) == [f"trust {checkout / 'mise.toml'}"]


def test_a_symlinked_checkout_shown_by_its_real_path_is_pending(repo, mise_on_path):
    link = repo.parent / "linked-checkout"
    link.symlink_to(repo)
    machine = Mise(shown=str(repo))
    assert mise_trust.pending(tooling(repo, machine), link) == [f"trust {link / 'mise.toml'}"]


def test_nothing_is_pending_without_mise_because_the_step_could_not_act(repo, monkeypatch):
    monkeypatch.setattr("dotfiles_setup.mise_trust.shutil.which", lambda name: None)
    assert mise_trust.pending(tooling(repo, Mise()), repo) == []


def test_a_config_is_pending_when_an_earlier_step_installs_mise(repo, monkeypatch):
    monkeypatch.setattr("dotfiles_setup.mise_trust.shutil.which", lambda name: None)
    machine = Mise()
    assert mise_trust.pending(tooling(repo, machine), repo, installing={"mise"}) == [f"trust {repo / 'mise.toml'}"]
    assert machine.calls == []


def test_an_untrusted_config_is_trusted_and_recorded(repo, mise_on_path):
    machine, tracker = Mise(), Tracker()
    mise_trust.trust_dotfiles_config(tooling(repo, machine), repo, tracker)
    assert machine.trust_calls() == [["mise", "trust", str(repo / "mise.toml")]]
    assert tracker.entries == [f"MISE_TRUSTED:{repo / 'mise.toml'}"]


def test_a_trusted_config_is_left_alone(repo, mise_on_path):
    machine, tracker = Mise(status="trusted"), Tracker()
    mise_trust.trust_dotfiles_config(tooling(repo, machine), repo, tracker)
    assert machine.trust_calls() == []
    assert tracker.entries == []


def test_a_dry_run_trusts_nothing(repo, mise_on_path):
    machine, tracker = Mise(), Tracker()
    mise_trust.trust_dotfiles_config(tooling(repo, machine, dry_run=True), repo, tracker)
    assert machine.trust_calls() == []
    assert tracker.entries == []


def test_a_failed_status_read_warns_and_trusts_nothing(repo, mise_on_path, capsys):
    machine, tracker = Mise(show_status=1), Tracker()
    mise_trust.trust_dotfiles_config(tooling(repo, machine), repo, tracker)
    assert machine.trust_calls() == []
    assert tracker.entries == []
    assert "Could not read the mise trust status" in capsys.readouterr().out


def test_a_failed_status_read_is_not_pending(repo, mise_on_path):
    assert mise_trust.pending(tooling(repo, Mise(show_status=1)), repo) == []


def test_a_failed_trust_warns_and_records_nothing(repo, mise_on_path, capsys):
    tracker = Tracker()
    mise_trust.trust_dotfiles_config(tooling(repo, Mise(trust_status=1)), repo, tracker)
    assert tracker.entries == []
    assert "mise trust" in capsys.readouterr().out
