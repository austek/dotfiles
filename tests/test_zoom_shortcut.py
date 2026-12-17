import ast
import json
import shlex
from types import SimpleNamespace

import pytest
from dotfiles_setup import tools
from dotfiles_setup import zoom_shortcut as zs
from dotfiles_setup.log import Logger
from dotfiles_setup.rollback import RollbackLog

WANTED = {"zoom", "x11-utils"}


class Gsettings:
    """Fakes gsettings: `get` answers from a dict keyed by (schema, key); `set` is recorded."""

    def __init__(self, values, failing=()):
        self.values = values
        self.sets = []
        self.failing = failing

    def __call__(self, argv, **kwargs):
        if argv[1] == "get":
            value = self.values.get((argv[2], argv[3]))
            return SimpleNamespace(returncode=0 if value is not None else 1, stdout=(value or "") + "\n", stderr="")
        self.sets.append(argv[2:])
        return SimpleNamespace(returncode=1 if argv[3] in self.failing else 0, stdout="", stderr="")


@pytest.fixture
def installed(monkeypatch):
    present = {"zoom": "/usr/bin/zoom", "gsettings": "/usr/bin/gsettings"}
    monkeypatch.setattr("shutil.which", lambda name, path=None: present.get(name))
    return present


@pytest.fixture
def dotfiles(tmp_path):
    script = tmp_path / "dotfiles" / "optional-bin" / zs.SCRIPT
    script.parent.mkdir(parents=True)
    script.write_text("#!/bin/sh\n")
    script.chmod(0o755)
    return tmp_path / "dotfiles"


def make(tmp_path, machine, dry_run=False):
    home = tmp_path / "home"
    (home / ".local" / "bin").mkdir(parents=True, exist_ok=True)
    return tools.Tooling(Logger(dry_run=dry_run, verbosity=1), home, run=machine)


def values(tmp_path, registered="@as []", **overrides):
    item = {"name": f"'{zs.NAME}'", "command": f"'{tmp_path / 'home' / '.local' / 'bin' / zs.SCRIPT}'", "binding": "'<Super>z'"}
    item.update(overrides)
    found = {(zs.MEDIA_KEYS_SCHEMA, zs.CUSTOM_KEYS): registered}
    found.update({(zs.ITEM_SCHEMA, key): value for key, value in item.items()})
    return found


def test_the_script_is_linked_and_the_shortcut_registered(tmp_path, installed, dotfiles):
    machine = Gsettings(values(tmp_path, registered="['/other/']", binding="''"))
    t = make(tmp_path, machine)
    zs.configure_zoom_shortcut(t, WANTED, dotfiles)
    assert (t.home / ".local" / "bin" / zs.SCRIPT).resolve() == (dotfiles / "optional-bin" / zs.SCRIPT).resolve()
    assert [zs.ITEM_SCHEMA, "binding", '"<Super>z"'] in machine.sets
    assert [zs.ITEM_SCHEMA, "command", zs._gvariant_string(str(t.home / ".local" / "bin" / zs.SCRIPT))] in machine.sets
    assert [zs.MEDIA_KEYS_SCHEMA, zs.CUSTOM_KEYS, f'["/other/", "{zs.ITEM_PATH}"]'] in machine.sets


def test_a_converged_shortcut_is_left_alone(tmp_path, installed, dotfiles):
    machine = Gsettings(values(tmp_path, registered=repr([zs.ITEM_PATH])))
    zs.configure_zoom_shortcut(make(tmp_path, machine), WANTED, dotfiles)
    assert machine.sets == []


@pytest.mark.parametrize(
    ("packages", "missing"),
    [(WANTED - {"zoom"}, None), (WANTED - {"x11-utils"}, None), (WANTED, "zoom"), (WANTED, "gsettings")],
)
def test_nothing_happens_unless_zoom_and_the_desktop_packages_are_present(tmp_path, installed, dotfiles, packages, missing):
    installed.pop(missing, None)
    machine = Gsettings(values(tmp_path))
    t = make(tmp_path, machine)
    zs.configure_zoom_shortcut(t, packages, dotfiles)
    assert machine.sets == []
    assert not (t.home / ".local" / "bin" / zs.SCRIPT).exists()
    assert zs.pending(t, packages, dotfiles) == ()



def test_a_dry_run_changes_nothing(tmp_path, installed, dotfiles):
    machine = Gsettings(values(tmp_path))
    t = make(tmp_path, machine, dry_run=True)
    zs.configure_zoom_shortcut(t, WANTED, dotfiles)
    assert machine.sets == []
    assert not (t.home / ".local" / "bin" / zs.SCRIPT).exists()



def test_pending_lists_the_missing_link_and_binding(tmp_path, installed, dotfiles):
    t = make(tmp_path, Gsettings(values(tmp_path, binding="''")))
    rows = zs.pending(t, WANTED, dotfiles)
    assert rows == (f"link {t.home / '.local' / 'bin' / zs.SCRIPT}", f"bind {zs.BINDING} to {zs.SCRIPT}")


def test_pending_is_empty_once_linked_and_bound(tmp_path, installed, dotfiles):
    t = make(tmp_path, Gsettings(values(tmp_path, registered=repr([zs.ITEM_PATH]))))
    (t.home / ".local" / "bin" / zs.SCRIPT).symlink_to(dotfiles / "optional-bin" / zs.SCRIPT)
    assert zs.pending(t, WANTED, dotfiles) == ()


def test_no_script_means_no_binding(tmp_path, installed, capsys):
    machine = Gsettings(values(tmp_path, binding="''"))
    t = make(tmp_path, machine)
    assert zs.pending(t, WANTED, tmp_path / "empty") == ()
    zs.configure_zoom_shortcut(t, WANTED, tmp_path / "empty")
    captured = capsys.readouterr()
    assert machine.sets == []
    assert "was not bound" in captured.err + captured.out


def test_a_failed_link_means_no_binding(tmp_path, installed, dotfiles, monkeypatch, capsys):
    monkeypatch.setattr("dotfiles_setup.user_links.link_tool", lambda *args, **kwargs: None)
    machine = Gsettings(values(tmp_path, binding="''"))
    zs.configure_zoom_shortcut(make(tmp_path, machine), WANTED, dotfiles)
    captured = capsys.readouterr()
    assert machine.sets == []
    assert "was not bound" in captured.err + captured.out


def test_an_existing_executable_link_is_enough_to_bind_without_a_source(tmp_path, installed):
    machine = Gsettings(values(tmp_path, binding="''"))
    t = make(tmp_path, machine)
    link = t.home / ".local" / "bin" / zs.SCRIPT
    link.write_text("#!/bin/sh\n")
    link.chmod(0o755)
    assert zs.pending(t, WANTED, tmp_path / "empty") == (f"bind {zs.BINDING} to {zs.SCRIPT}",)


def test_an_unreadable_key_list_is_reported_and_left_alone(tmp_path, installed, dotfiles, capsys):
    machine = Gsettings({})
    zs.configure_zoom_shortcut(make(tmp_path, machine), WANTED, dotfiles)
    captured = capsys.readouterr()
    assert machine.sets == []
    assert "Could not read" in captured.err + captured.out
    assert "already set" not in captured.err + captured.out


def test_a_failed_set_is_reported_with_the_key(tmp_path, installed, dotfiles, capsys):
    machine = Gsettings(values(tmp_path), failing=("binding",))
    zs.configure_zoom_shortcut(make(tmp_path, machine), WANTED, dotfiles)
    captured = capsys.readouterr()
    assert "Failed to set the Zoom shortcut" in captured.err + captured.out
    assert "binding:" in captured.err + captured.out


def test_a_failed_command_write_stops_before_the_binding_and_registration(tmp_path, installed, dotfiles):
    machine = Gsettings(values(tmp_path, binding="''"), failing=("command",))
    zs.configure_zoom_shortcut(make(tmp_path, machine), WANTED, dotfiles)
    assert [args[1] for args in machine.sets] == ["name", "command"]


def test_a_shortcut_saved_during_the_write_is_kept(tmp_path, installed, dotfiles):
    class Racing(Gsettings):
        def __call__(self, argv, **kwargs):
            if argv[1] == "set" and argv[3] == "binding":
                self.values[(zs.MEDIA_KEYS_SCHEMA, zs.CUSTOM_KEYS)] = "['/a/', '/b/']"
            return super().__call__(argv, **kwargs)

    machine = Racing(values(tmp_path, registered="['/a/']", binding="''"))
    zs.configure_zoom_shortcut(make(tmp_path, machine), WANTED, dotfiles)
    assert machine.sets[-1] == [zs.MEDIA_KEYS_SCHEMA, zs.CUSTOM_KEYS, f'["/a/", "/b/", "{zs.ITEM_PATH}"]']


def test_pending_counts_zoom_that_an_earlier_step_will_install(tmp_path, installed, dotfiles):
    del installed["zoom"]
    t = make(tmp_path, Gsettings(values(tmp_path, binding="''")))
    assert zs.pending(t, WANTED, dotfiles) == ()
    assert zs.pending(t, WANTED, dotfiles, installing={"zoom"}) != ()


def test_the_stored_command_keeps_its_shell_quotes_for_a_path_with_a_space(tmp_path, installed, dotfiles):
    machine = Gsettings(values(tmp_path, binding="''"))
    home = tmp_path / "my home"
    t = tools.Tooling(Logger(dry_run=False, verbosity=1), home, run=machine)
    zs._write_binding(t, [], None)
    stored = next(args[2] for args in machine.sets if args[1] == "command")
    assert ast.literal_eval(stored) == zs._expected(t)["command"]
    assert shlex.split(ast.literal_eval(stored)) == [str(home / ".local" / "bin" / zs.SCRIPT)]


def test_a_list_emptied_during_the_write_is_not_restored(tmp_path, installed, dotfiles):
    class Emptying(Gsettings):
        def __call__(self, argv, **kwargs):
            if argv[1] == "set" and argv[3] == "binding":
                self.values[(zs.MEDIA_KEYS_SCHEMA, zs.CUSTOM_KEYS)] = "@as []"
            return super().__call__(argv, **kwargs)

    machine = Emptying(values(tmp_path, registered="['/a/']", binding="''"))
    zs.configure_zoom_shortcut(make(tmp_path, machine), WANTED, dotfiles)
    assert machine.sets[-1] == [zs.MEDIA_KEYS_SCHEMA, zs.CUSTOM_KEYS, f'["{zs.ITEM_PATH}"]']


def test_an_unreadable_list_before_registering_stops_the_write(tmp_path, installed, dotfiles, capsys):
    class Vanishing(Gsettings):
        def __call__(self, argv, **kwargs):
            if argv[1] == "set" and argv[3] == "binding":
                del self.values[(zs.MEDIA_KEYS_SCHEMA, zs.CUSTOM_KEYS)]
            return super().__call__(argv, **kwargs)

    machine = Vanishing(values(tmp_path, registered="['/a/']", binding="''"))
    zs.configure_zoom_shortcut(make(tmp_path, machine), WANTED, dotfiles)
    captured = capsys.readouterr()
    assert all(args[1] != zs.CUSTOM_KEYS for args in machine.sets)
    assert "could not re-read" in captured.err + captured.out


def test_an_unregistered_item_is_recorded_for_reset(tmp_path, installed, dotfiles):
    machine = Gsettings(values(tmp_path, registered="['/other/']", binding="''"))
    log = RollbackLog(tmp_path / "rollback.log")
    zs.configure_zoom_shortcut(make(tmp_path, machine), WANTED, dotfiles, log)
    entry = next(line for line in log.entries() if line.startswith("GSETTINGS_CHANGED:"))
    previous = json.loads(entry.removeprefix("GSETTINGS_CHANGED:"))
    assert [zs.ITEM_SCHEMA, "binding", None] in previous


def test_the_command_is_quoted_for_a_path_with_a_space(tmp_path, installed, dotfiles):
    home = tmp_path / "my home"
    t = tools.Tooling(Logger(dry_run=False, verbosity=1), home, run=Gsettings({}))
    command = zs._expected(t)["command"]
    assert shlex.split(command) == [str(home / ".local" / "bin" / zs.SCRIPT)]


@pytest.mark.parametrize("key", ["name", "command"])
def test_a_stale_item_is_rewritten_without_duplicating_the_path(tmp_path, installed, dotfiles, key):
    machine = Gsettings(values(tmp_path, registered=repr([zs.ITEM_PATH]), **{key: "'old'"}))
    zs.configure_zoom_shortcut(make(tmp_path, machine), WANTED, dotfiles)
    assert [zs.MEDIA_KEYS_SCHEMA, zs.CUSTOM_KEYS, f'["{zs.ITEM_PATH}"]'] in machine.sets
    assert any(args[1] == key for args in machine.sets)


def test_the_previous_values_are_recorded_before_the_write(tmp_path, installed, dotfiles):
    registered = repr(["/other/", zs.ITEM_PATH])
    machine = Gsettings(values(tmp_path, registered=registered, binding="'<Super>q'"))
    log = RollbackLog(tmp_path / "rollback.log")
    zs.configure_zoom_shortcut(make(tmp_path, machine), WANTED, dotfiles, log)
    items, shared = [json.loads(line.removeprefix("GSETTINGS_CHANGED:")) for line in log.entries() if line.startswith("GSETTINGS_CHANGED:")]
    assert [zs.ITEM_SCHEMA, "binding", "'<Super>q'"] in items
    assert shared == [[zs.MEDIA_KEYS_SCHEMA, zs.CUSTOM_KEYS, zs._gvariant_list(["/other/", zs.ITEM_PATH])]]


def test_the_rollback_value_and_the_registration_come_from_the_same_read(tmp_path, installed, dotfiles):
    class Racing(Gsettings):
        def __call__(self, argv, **kwargs):
            if argv[1] == "get" and argv[3] == zs.CUSTOM_KEYS and self.reads:
                self.values[(zs.MEDIA_KEYS_SCHEMA, zs.CUSTOM_KEYS)] = "['/a/', '/b/']"
            self.reads += argv[1] == "get" and argv[3] == zs.CUSTOM_KEYS
            return super().__call__(argv, **kwargs)

        reads = 0

    log = RollbackLog(tmp_path / "rollback.log")
    machine = Racing(values(tmp_path, registered="['/a/']", binding="''"))
    zs.configure_zoom_shortcut(make(tmp_path, machine), WANTED, dotfiles, log)
    *_, shared = [json.loads(line.removeprefix("GSETTINGS_CHANGED:")) for line in log.entries() if line.startswith("GSETTINGS_CHANGED:")]
    written = ast.literal_eval(machine.sets[-1][2])
    assert ast.literal_eval(shared[0][2]) == [p for p in written if p != zs.ITEM_PATH]


def test_the_shared_list_is_recorded_only_once_it_is_about_to_change(tmp_path, installed, dotfiles):
    class Failing(Gsettings):
        def __call__(self, argv, **kwargs):
            if argv[1] == "set" and argv[3] == "command":
                return SimpleNamespace(returncode=1, stdout="", stderr="denied")
            return super().__call__(argv, **kwargs)

    log = RollbackLog(tmp_path / "rollback.log")
    machine = Failing(values(tmp_path, registered="['/other/']", binding="''"))
    zs.configure_zoom_shortcut(make(tmp_path, machine), WANTED, dotfiles, log)
    entries = [line for line in log.entries() if line.startswith("GSETTINGS_CHANGED:")]
    assert len(entries) == 1
    rows = json.loads(entries[0].removeprefix("GSETTINGS_CHANGED:"))
    assert all(key != zs.CUSTOM_KEYS for _, key, _ in rows)


@pytest.mark.parametrize("char", ["\u0085", " ", "\x07", "\U0001f600", '"', "\\"])
def test_a_string_with_an_awkward_character_is_written_in_gvariant_escapes(char):
    text = zs._gvariant_string(f"/a{char}b")
    assert "\\x" not in text
    assert ast.literal_eval(text) == f"/a{char}b"


def test_a_converged_shortcut_records_nothing(tmp_path, installed, dotfiles):
    machine = Gsettings(values(tmp_path, registered=repr([zs.ITEM_PATH])))
    log = RollbackLog(tmp_path / "rollback.log")
    zs.configure_zoom_shortcut(make(tmp_path, machine), WANTED, dotfiles, log)
    assert not any(line.startswith("GSETTINGS_CHANGED:") for line in log.entries())
