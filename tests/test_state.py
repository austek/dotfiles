import json

import pytest
from dotfiles_setup.state import (
    MachineState,
    load_state,
    package_dir,
    save_state,
    state_dir,
    state_file,
)


def _sample_state(**overrides):
    fields = {
        "preset_name": "work",
        "backend": "apt",
        "package_file": "/home/user/.config/dotfiles/packages/work.txt",
        "applied_package_names": ("curl", "zsh"),
        "overlay_root": None,
        "created_at": "2026-09-10T00:00:00",
        "updated_at": "2026-09-10T00:00:00",
    }
    fields.update(overrides)
    return MachineState(**fields)


def test_state_paths_derive_from_base_dir(tmp_path):
    assert state_file(tmp_path) == tmp_path / "state.json"
    assert package_dir(tmp_path) == tmp_path / "packages"


def test_state_paths_resolve_home_lazily(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    assert state_dir() == tmp_path / ".config" / "dotfiles"


def test_load_state_returns_none_when_file_missing(tmp_path):
    assert load_state(tmp_path / "state.json") is None


def test_load_state_warns_and_returns_none_for_corrupt_file(tmp_path, capsys):
    state_file = tmp_path / "state.json"
    state_file.write_text("{not json")
    assert load_state(state_file) is None
    assert str(state_file) in capsys.readouterr().err


def test_load_state_warns_and_returns_none_for_unreadable_file(tmp_path, monkeypatch, capsys):
    state_file = tmp_path / "state.json"
    state_file.write_text("{}")

    def deny(self, *args, **kwargs):
        raise PermissionError("denied")

    monkeypatch.setattr(type(state_file), "read_text", deny)
    assert load_state(state_file) is None
    assert str(state_file) in capsys.readouterr().err


def test_save_then_load_round_trips(tmp_path):
    state_file = tmp_path / "nested" / "state.json"
    state = _sample_state()
    save_state(state, state_file)
    assert load_state(state_file) == state


def test_save_state_creates_parent_directories(tmp_path):
    state_file = tmp_path / "a" / "b" / "state.json"
    save_state(_sample_state(), state_file)
    assert state_file.is_file()


def test_a_failed_save_keeps_the_previous_state(tmp_path, monkeypatch):
    state_file = tmp_path / "state.json"
    save_state(_sample_state(), state_file)

    def fail(*_args):
        raise OSError("disk full")

    monkeypatch.setattr("dotfiles_setup.state.os.replace", fail)
    new_state = _sample_state(preset_name="home")
    with pytest.raises(OSError):
        save_state(new_state, state_file)
    assert load_state(state_file) == _sample_state()
    assert [p.name for p in tmp_path.iterdir()] == ["state.json"]


def test_round_trips_optional_overlay_root_as_none(tmp_path):
    state_file = tmp_path / "state.json"
    save_state(_sample_state(overlay_root=None), state_file)
    loaded = load_state(state_file)
    assert loaded.overlay_root is None


def test_round_trips_optional_overlay_root_when_set(tmp_path):
    state_file = tmp_path / "state.json"
    save_state(
        _sample_state(overlay_root="/home/user/.dotfiles-private"),
        state_file,
    )
    loaded = load_state(state_file)
    assert loaded.overlay_root == "/home/user/.dotfiles-private"


def test_load_state_defaults_optouts_migrated_for_an_older_state_file(tmp_path):
    state_file = tmp_path / "state.json"
    save_state(_sample_state(), state_file)
    data = json.loads(state_file.read_text())
    del data["optouts_migrated"]
    state_file.write_text(json.dumps(data))
    loaded = load_state(state_file)
    assert loaded is not None
    assert loaded.optouts_migrated is False


def test_optouts_migrated_round_trips(tmp_path):
    state_file = tmp_path / "state.json"
    save_state(_sample_state(optouts_migrated=True), state_file)
    assert load_state(state_file).optouts_migrated is True


def test_applied_package_names_round_trips_as_a_tuple(tmp_path):
    """JSON has no tuple type — a naive MachineState(**json.loads(...)) would
    load applied_package_names back as a list, breaking dataclass equality
    against the tuple the caller saved. load_state must convert it back."""
    state_file = tmp_path / "state.json"
    save_state(_sample_state(applied_package_names=("bat", "curl", "zsh")), state_file)
    loaded = load_state(state_file)
    assert loaded.applied_package_names == ("bat", "curl", "zsh")
    assert isinstance(loaded.applied_package_names, tuple)


def test_the_remote_control_answer_survives_a_save_and_load(tmp_path):
    save_state(_sample_state(remote_control=True), tmp_path / "state.json")
    assert load_state(tmp_path / "state.json").remote_control is True


def test_a_state_file_from_before_the_answer_loads_without_one(tmp_path):
    fields = json.loads(json.dumps(_sample_state().__dict__))
    fields.pop("remote_control", None)
    (tmp_path / "state.json").write_text(json.dumps(fields))
    assert load_state(tmp_path / "state.json").remote_control is None
