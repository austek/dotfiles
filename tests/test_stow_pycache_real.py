import os
import shutil
from pathlib import Path

import pytest
from dotfiles_setup import overlay_migrate, rollback, stow
from dotfiles_setup.log import Logger
from dotfiles_setup.rollback import RollbackLog
from dotfiles_setup.tooling import Tooling

pytestmark = pytest.mark.skipif(shutil.which("stow") is None, reason="stow is not installed")

SCRIPT = ".local/bin/tool.py"
CACHE = ".local/bin/__pycache__/tool.cpython-314.pyc"


def _package(root: Path, files=(SCRIPT, CACHE)) -> Path:
    for rel in files:
        path = root / "p" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(rel)
    (root / ".stow-packages").write_text("p\n")
    return root


def _plan(tmp_path: Path, monkeypatch, *, overlay=False) -> stow.StowPlan:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    public = tmp_path / "repo"
    public.mkdir()
    private = _package(tmp_path / "overlay") if overlay else None
    if not overlay:
        _package(public)
    tooling = Tooling(Logger(dry_run=False), home)
    return stow.StowPlan(tooling, public, private, False, tmp_path / "bk", "s", RollbackLog(tmp_path / "log"), "work")


def _foreign_cache_link(home: Path, tmp_path: Path) -> Path:
    link = home / CACHE
    link.parent.mkdir(parents=True)
    link.symlink_to(tmp_path / "another-checkout.pyc")
    return link


def _stow_package(plan: stow.StowPlan) -> bool:
    return stow.stow_common_to_home(plan, []) if plan.overlay_root is None else stow.stow_overlay_to_home(plan)


@pytest.mark.parametrize("overlay", [False, True], ids=["public", "overlay"])
def test_a_cache_file_in_a_package_is_neither_linked_nor_a_conflict(tmp_path, monkeypatch, overlay):
    plan = _plan(tmp_path, monkeypatch, overlay=overlay)
    foreign = _foreign_cache_link(plan.t.home, tmp_path)
    assert _stow_package(plan)
    assert (plan.t.home / SCRIPT).is_symlink()
    assert os.readlink(foreign) == str(tmp_path / "another-checkout.pyc")


@pytest.mark.parametrize("overlay", [False, True], ids=["public", "overlay"])
def test_a_cache_file_does_not_hide_the_package_from_rollback(tmp_path, monkeypatch, overlay):
    plan = _plan(tmp_path, monkeypatch, overlay=overlay)
    assert _stow_package(plan)
    action = "STOW_PRIVATE" if overlay else "STOW_HOME"
    assert f"{action}:p" in plan.changes.path.read_text()


def test_a_cache_file_is_not_a_pending_link(tmp_path, monkeypatch):
    plan = _plan(tmp_path, monkeypatch)
    assert stow.stow_common_to_home(plan, [])
    assert stow.pending_links(plan) == ()


def test_an_overlay_cache_file_leaves_a_public_link_at_its_path_alone(tmp_path, monkeypatch):
    plan = _plan(tmp_path, monkeypatch, overlay=True)
    _package(plan.dotfiles_dir)
    link = plan.t.home / CACHE
    link.parent.mkdir(parents=True)
    link.symlink_to(plan.dotfiles_dir / "p" / CACHE)
    assert stow.stow_overlay_to_home(plan)
    assert link.resolve() == plan.dotfiles_dir / "p" / CACHE


def test_cache_files_do_not_count_toward_the_unfold_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(stow, "UNFOLD_LIMIT", 1)
    plan = _plan(tmp_path, monkeypatch)
    assert stow.stow_common_to_home(plan, [])


def _migration_restow(plan: stow.StowPlan) -> None:
    overlay_migrate._restow(plan.t, plan.overlay_root, ["p"])


def _rollback_restow(plan: stow.StowPlan) -> None:
    context = rollback.RollbackContext(plan.t, plan.changes, plan.dotfiles_dir, plan.overlay_root)
    rollback._restow_overlay(context, "p")


@pytest.mark.parametrize("restow", [_migration_restow, _rollback_restow], ids=["migration", "rollback"])
def test_the_other_restows_skip_cache_files(tmp_path, monkeypatch, restow):
    plan = _plan(tmp_path, monkeypatch, overlay=True)
    foreign = _foreign_cache_link(plan.t.home, tmp_path)
    restow(plan)
    assert (plan.t.home / SCRIPT).is_symlink()
    assert os.readlink(foreign) == str(tmp_path / "another-checkout.pyc")
