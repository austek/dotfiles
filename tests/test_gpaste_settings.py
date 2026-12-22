import json
from types import SimpleNamespace

import pytest
from dotfiles_setup import gpaste_settings as gp
from dotfiles_setup import tools
from dotfiles_setup.log import Logger
from dotfiles_setup.rollback import RollbackLog

PACKAGES = {gp.PACKAGE}


class Gsettings:
    """Fakes gsettings: `get` answers from `values`, a missing key fails; `set` is recorded and fails for keys in `failing`."""

    def __init__(self, values, failing=()):
        self.values = dict(values)
        self.sets = []
        self.failing = failing

    def __call__(self, argv, **kwargs):
        if argv[1] == "get":
            value = self.values.get(argv[3])
            return SimpleNamespace(returncode=0 if value is not None else 1, stdout=(value or "") + "\n", stderr="")
        self.sets.append(argv[2:])
        return SimpleNamespace(returncode=1 if argv[3] in self.failing else 0, stdout="", stderr="boom")


@pytest.fixture
def on_path(monkeypatch):
    present = {"gsettings": "/usr/bin/gsettings"}
    monkeypatch.setattr("dotfiles_setup.gpaste_settings.shutil.which", lambda name, path=None: present.get(name))
    return present


def make(tmp_path, machine, dry_run=False):
    return tools.Tooling(Logger(dry_run=dry_run, verbosity=1), tmp_path, run=machine)


def converged(**overrides):
    return {**gp.SETTINGS, **overrides}


def test_the_settings_clear_every_shortcut_and_turn_on_every_flag():
    assert gp.SETTINGS == {
        "launch-ui": "''", "make-password": "''", "pop": "''", "show-history": "''",
        "sync-clipboard-to-primary": "''", "sync-primary-to-clipboard": "''", "upload": "''",
        "growing-lines": "true", "open-centered": "true", "trim-items": "true",
        "track-extension-state": "true", "images-support": "true", "track-changes": "true",
    }


def test_matching_settings_are_not_pending(tmp_path, on_path):
    assert gp.pending(make(tmp_path, Gsettings(converged())), PACKAGES) == ()


def test_a_differing_key_is_pending(tmp_path, on_path):
    machine = Gsettings(converged(**{"images-support": "false", "pop": "'<Ctrl><Alt>V'"}))

    assert gp.pending(make(tmp_path, machine), PACKAGES) == ("set pop to ''", "set images-support to true")


def test_nothing_is_pending_without_the_gpaste_package(tmp_path, on_path):
    machine = Gsettings(converged(**{"images-support": "false"}))

    assert gp.pending(make(tmp_path, machine), set()) == ()
    assert machine.sets == []


def test_nothing_is_pending_without_gsettings(tmp_path, on_path):
    on_path.clear()
    machine = Gsettings(converged(**{"images-support": "false"}))

    assert gp.pending(make(tmp_path, machine), PACKAGES) == ()


def test_an_unreadable_schema_is_not_pending_on_its_own(tmp_path, on_path):
    assert gp.pending(make(tmp_path, Gsettings({})), PACKAGES) == ()


def test_every_key_is_pending_when_an_earlier_step_installs_gpaste(tmp_path, on_path):
    pending = gp.pending(make(tmp_path, Gsettings({})), PACKAGES, installing={gp.PACKAGE})

    assert len(pending) == len(gp.SETTINGS)


def test_only_differing_keys_are_written(tmp_path, on_path):
    machine = Gsettings(converged(**{"images-support": "false", "trim-items": "false"}))

    gp.configure_gpaste(make(tmp_path, machine), PACKAGES)

    assert machine.sets == [[gp.SCHEMA, "trim-items", "true"], [gp.SCHEMA, "images-support", "true"]]


def test_previous_values_are_recorded_before_the_writes(tmp_path, on_path):
    log = RollbackLog(tmp_path / "rollback.log")
    machine = Gsettings(converged(**{"images-support": "false", "pop": "'<Ctrl><Alt>V'"}))

    gp.configure_gpaste(make(tmp_path, machine), PACKAGES, log)

    entry = next(line for line in log.entries() if line.startswith("GSETTINGS_CHANGED:"))
    assert json.loads(entry.removeprefix("GSETTINGS_CHANGED:")) == [
        [gp.SCHEMA, "pop", "'<Ctrl><Alt>V'"], [gp.SCHEMA, "images-support", "false"],
    ]


def test_converged_settings_write_and_record_nothing(tmp_path, on_path):
    log = RollbackLog(tmp_path / "rollback.log")
    machine = Gsettings(converged())

    gp.configure_gpaste(make(tmp_path, machine), PACKAGES, log)

    assert machine.sets == []
    assert log.entries() == []


def test_a_dry_run_writes_and_records_nothing(tmp_path, on_path):
    log = RollbackLog(tmp_path / "rollback.log")
    machine = Gsettings(converged(**{"images-support": "false"}))

    gp.configure_gpaste(make(tmp_path, machine, dry_run=True), PACKAGES, log)

    assert machine.sets == []
    assert log.entries() == []


def test_a_failed_write_stops_the_remaining_writes_and_keeps_the_record(tmp_path, on_path):
    log = RollbackLog(tmp_path / "rollback.log")
    machine = Gsettings(converged(**{"pop": "'x'", "images-support": "false"}), failing=("pop",))

    gp.configure_gpaste(make(tmp_path, machine), PACKAGES, log)

    assert machine.sets == [[gp.SCHEMA, "pop", "''"]]
    assert log.entries() == [f'GSETTINGS_CHANGED:{json.dumps([[gp.SCHEMA, "pop", "'x'"], [gp.SCHEMA, "images-support", "false"]])}']


def test_one_unreadable_key_writes_nothing_and_warns(tmp_path, on_path, capsys):
    values = converged(**{"images-support": "false"})
    del values["upload"]
    machine = Gsettings(values)

    gp.configure_gpaste(make(tmp_path, machine), PACKAGES)

    assert machine.sets == []
    assert "Could not read upload" in capsys.readouterr().out


def test_one_unreadable_key_is_not_pending(tmp_path, on_path):
    values = converged(**{"images-support": "false"})
    del values["upload"]

    assert gp.pending(make(tmp_path, Gsettings(values)), PACKAGES) == ()


def test_the_step_skips_without_the_gpaste_package(tmp_path, on_path):
    machine = Gsettings(converged(**{"images-support": "false"}))

    gp.configure_gpaste(make(tmp_path, machine), set())

    assert machine.sets == []
