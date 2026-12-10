from types import SimpleNamespace

import pytest
from cli_support import stub_subprocess
from dotfiles_setup import path_dirs, state
from dotfiles_setup.cli import Env, main
from dotfiles_setup.result import Err


def test_main_overlay_clone_clones_to_default_dest(tmp_path, monkeypatch):
    default_root = tmp_path / "dotfiles-overlay"
    monkeypatch.setattr("dotfiles_setup.overlay.DEFAULT_OVERLAY_ROOT", default_root)
    calls = stub_subprocess(monkeypatch, stdout="")
    assert main(["overlay", "clone", "--repo", "git@github.com:you/dotfiles-overlay.git"]) == 0
    assert calls == [["git", "clone", "git@github.com:you/dotfiles-overlay.git", str(default_root)]]


def test_the_private_command_still_clones_and_says_it_is_deprecated(tmp_path, monkeypatch, capsys):
    default_root = tmp_path / "dotfiles-overlay"
    monkeypatch.setattr("dotfiles_setup.overlay.DEFAULT_OVERLAY_ROOT", default_root)
    calls = stub_subprocess(monkeypatch, stdout="")
    assert main(["private", "clone", "--repo", "git@example.com/x.git"]) == 0
    assert calls == [["git", "clone", "git@example.com/x.git", str(default_root)]]
    assert "'dfctl private' is deprecated; use 'dfctl overlay'." in capsys.readouterr().err


def test_the_overlay_command_prints_no_deprecation_notice(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("dotfiles_setup.overlay.DEFAULT_OVERLAY_ROOT", tmp_path / "dotfiles-overlay")
    stub_subprocess(monkeypatch, stdout="")
    main(["overlay", "clone", "--repo", "git@example.com/x.git"])
    assert "deprecated" not in capsys.readouterr().err


def test_main_overlay_clone_honors_dest_override(tmp_path):
    dest = tmp_path / "custom-dest"
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    argv = ["overlay", "clone", "--repo", "git@example.com/x.git", "--dest", str(dest)]
    assert main(argv, Env(run=run)) == 0
    assert calls[0][-1] == str(dest)


def _save_preset(tmp_path, preset_name):
    state.save_state(state.MachineState(
        preset_name=preset_name, backend="apt", package_file="x", applied_package_names=(),
        overlay_root=None, created_at="t", updated_at="t",
    ), state.state_file(tmp_path))


def test_main_foothold_restart_restarts_the_installed_footholds(tmp_path, monkeypatch):
    _save_preset(tmp_path, "homelab")
    restarted = []
    monkeypatch.setattr(
        "dotfiles_setup.foothold.restart_footholds",
        lambda logger, run, path_entries, account: restarted.append((path_entries, account)) or True,
    )
    assert main(["foothold", "restart"], Env(state_dir=tmp_path)) == 0
    assert restarted == [(path_dirs.load(Env().dotfiles_dir, None).value, "all")]


def test_main_foothold_restart_fails_when_the_restart_fails(tmp_path, monkeypatch):
    _save_preset(tmp_path, "homelab")
    monkeypatch.setattr("dotfiles_setup.foothold.restart_footholds", lambda logger, run, path_entries, account: False)
    assert main(["foothold", "restart"], Env(state_dir=tmp_path)) == 1


def test_main_foothold_start_starts_the_named_account(tmp_path, monkeypatch):
    _save_preset(tmp_path, "homelab")
    started = []
    monkeypatch.setattr(
        "dotfiles_setup.foothold.start_footholds",
        lambda logger, run, path_entries, account: started.append((path_entries, account)) or True,
    )
    assert main(["foothold", "start", "burst"], Env(state_dir=tmp_path)) == 0
    assert started == [(path_dirs.load(Env().dotfiles_dir, None).value, "burst")]


def test_main_foothold_stop_stops_every_account_by_default(tmp_path, monkeypatch):
    _save_preset(tmp_path, "homelab")
    stopped = []
    monkeypatch.setattr(
        "dotfiles_setup.foothold.stop_footholds", lambda logger, run, account: stopped.append(account) or True,
    )
    assert main(["foothold", "stop"], Env(state_dir=tmp_path)) == 0
    assert stopped == ["all"]


def test_main_foothold_stop_does_not_need_the_path_list(tmp_path, monkeypatch):
    _save_preset(tmp_path, "homelab")
    monkeypatch.setattr("dotfiles_setup.path_dirs.load", lambda *_: Err("path_dirs.txt is malformed"))
    monkeypatch.setattr("dotfiles_setup.foothold.stop_footholds", lambda logger, run, account: True)
    assert main(["foothold", "stop"], Env(state_dir=tmp_path)) == 0
    assert main(["foothold", "start"], Env(state_dir=tmp_path)) == 2


def test_main_foothold_stop_fails_when_the_stop_fails(tmp_path, monkeypatch):
    _save_preset(tmp_path, "homelab")
    monkeypatch.setattr("dotfiles_setup.foothold.stop_footholds", lambda logger, run, account: False)
    assert main(["foothold", "stop", "main"], Env(state_dir=tmp_path)) == 1


@pytest.mark.parametrize("command", ["start", "stop"])
def test_main_foothold_start_and_stop_without_a_saved_preset_exit_2(tmp_path, command):
    assert main(["foothold", command], Env(state_dir=tmp_path)) == 2


def test_main_foothold_restart_without_a_saved_preset_exits_2(tmp_path):
    assert main(["foothold", "restart"], Env(state_dir=tmp_path)) == 2


def test_main_overlay_clone_dry_run_does_not_clone(tmp_path, monkeypatch, capsys):
    def unexpected_run(argv, **kwargs):
        raise AssertionError("git clone should not run in dry-run mode")

    monkeypatch.setattr("dotfiles_setup.tooling.subprocess.run", unexpected_run)

    dest = tmp_path / "dotfiles-overlay"
    assert main(["overlay", "clone", "--repo", "git@example.com/x.git", "--dest", str(dest), "--dry-run"]) == 0
    assert "DRY-RUN" in capsys.readouterr().out
    assert not dest.exists()


def test_main_overlay_clone_returns_nonzero_on_git_failure(tmp_path, monkeypatch, capsys):
    stub_subprocess(monkeypatch, returncode=128, stdout="", stderr="fatal: repository not found")
    dest = tmp_path / "dotfiles-overlay"
    assert main(["overlay", "clone", "--repo", "git@example.com/x.git", "--dest", str(dest)]) == 128
    assert "not found" in capsys.readouterr().err


def _save_overlay(tmp_path, overlay_root):
    state.save_state(state.MachineState(
        preset_name="personal", backend="apt", package_file="x", applied_package_names=("jq",),
        overlay_root=overlay_root, created_at="t", updated_at="t",
    ), state.state_file(tmp_path))


def _no_overlay(monkeypatch, tmp_path):
    monkeypatch.setenv("DOTFILES_OVERLAY_ROOT", str(tmp_path / "gone"))


def test_main_overlay_forget_clears_a_missing_overlay_from_the_saved_state(tmp_path, monkeypatch):
    _no_overlay(monkeypatch, tmp_path)
    _save_overlay(tmp_path, str(tmp_path / "gone"))
    assert main(["overlay", "forget"], Env(state_dir=tmp_path)) == 0
    saved = state.load_state(state.state_file(tmp_path))
    assert (saved.overlay_root, saved.applied_package_names) == (None, ("jq",))


def test_main_overlay_forget_refuses_while_the_overlay_exists(tmp_path, monkeypatch, capsys):
    present = tmp_path / "overlay"
    present.mkdir()
    monkeypatch.setenv("DOTFILES_OVERLAY_ROOT", str(present))
    _save_overlay(tmp_path, str(present))
    assert main(["overlay", "forget"], Env(state_dir=tmp_path)) == 1
    assert state.load_state(state.state_file(tmp_path)).overlay_root == str(present)
    err = capsys.readouterr().err
    assert str(present) in err
    assert "Unstow its packages" in err


def test_main_overlay_forget_refuses_when_apply_now_uses_a_different_overlay(tmp_path, monkeypatch, capsys):
    present = tmp_path / "local-overlay"
    present.mkdir()
    monkeypatch.setenv("DOTFILES_OVERLAY_ROOT", str(present))
    _save_overlay(tmp_path, str(tmp_path / "gone"))
    assert main(["overlay", "forget"], Env(state_dir=tmp_path)) == 1
    assert state.load_state(state.state_file(tmp_path)).overlay_root == str(tmp_path / "gone")
    err = capsys.readouterr().err
    assert f"already uses the overlay at {present}" in err
    assert "Unstow" not in err


def test_main_overlay_forget_without_a_saved_preset_exits_2(tmp_path, monkeypatch):
    _no_overlay(monkeypatch, tmp_path)
    assert main(["overlay", "forget"], Env(state_dir=tmp_path)) == 2


def test_main_overlay_forget_with_no_saved_overlay_changes_nothing(tmp_path, monkeypatch):
    _no_overlay(monkeypatch, tmp_path)
    _save_overlay(tmp_path, None)
    before = state.state_file(tmp_path).read_text()
    assert main(["overlay", "forget"], Env(state_dir=tmp_path)) == 0
    assert state.state_file(tmp_path).read_text() == before


def test_main_overlay_forget_dry_run_leaves_the_state_alone(tmp_path, monkeypatch):
    _no_overlay(monkeypatch, tmp_path)
    _save_overlay(tmp_path, str(tmp_path / "gone"))
    before = state.state_file(tmp_path).read_text()
    assert main(["overlay", "forget", "--dry-run"], Env(state_dir=tmp_path)) == 0
    assert state.state_file(tmp_path).read_text() == before
