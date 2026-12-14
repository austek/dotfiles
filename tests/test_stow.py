from pathlib import Path
from types import SimpleNamespace

import pytest
from dotfiles_setup import stow, tools
from dotfiles_setup.log import Logger
from dotfiles_setup.rollback import RollbackLog


class Stower:
    """Stands in for stow, git and everything else: simulates one conflict and records every call."""

    def __init__(self, conflict=".rc", stow_rc=0, git_rc=0, link_despite_failure=False):
        self.link_despite_failure = link_despite_failure
        self.calls = []
        self.conflict = conflict
        self.stow_rc = stow_rc
        self.git_rc = git_rc

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), kwargs.get("cwd")))
        if argv[0] == "git":
            return SimpleNamespace(returncode=self.git_rc, stdout="", stderr="")
        if "--simulate" in argv:
            line = f"  * existing target is neither a link nor a directory: {self.conflict}"
            return SimpleNamespace(returncode=0, stdout="", stderr=line)
        if self.stow_rc == 0 or self.link_despite_failure:
            self._link(argv, kwargs.get("cwd"))
        return SimpleNamespace(returncode=self.stow_rc, stdout="", stderr="stow failed" if self.stow_rc else "")

    def _link(self, argv, cwd):
        """Does what stow does for each package: link its files into the target."""
        target = next((Path(a.split("=", 1)[1]) for a in argv if a.startswith("--target=")), None)
        if target is None:
            return
        for package in (a for a in argv[1:] if not a.startswith("--")):
            files = sorted(p for p in (Path(cwd) / package).rglob("*") if p.is_file())
            if files:
                link = target / files[0].relative_to(Path(cwd) / package)
                link.parent.mkdir(parents=True, exist_ok=True)
                if not link.exists():
                    link.symlink_to(files[0])

    def stow_calls(self):
        return [argv[1:] for argv, _ in self.calls if argv[0] == "stow" and "--simulate" not in argv]


@pytest.fixture
def world(tmp_path):
    home = tmp_path / "home"
    repo = tmp_path / "repo"
    home.mkdir()
    repo.mkdir()
    return SimpleNamespace(tmp=tmp_path, home=home, repo=repo)


def plan_for(world, runner=None, force=True, private=None, dry_run=False, backup_root=None, preset=""):
    runner = runner or Stower()
    t = tools.Tooling(Logger(dry_run=dry_run, verbosity=1), world.home, run=runner)
    return stow.StowPlan(
        t, world.repo, private, force, backup_root or world.tmp / "backups", "T1",
        RollbackLog(world.tmp / "rollback.log"), preset,
    ), runner


def backups(world, name):
    return [p for p in (world.tmp / "backups").glob(f"T1.*/{name}")]


def test_rule033_force_backs_up_the_conflicting_file_and_removes_the_staging_dir(world):
    plan, _ = plan_for(world)
    (world.home / ".rc").write_text("original")
    assert stow.stow_with_backup(plan, [f"--target={world.home}", "pkg"], world.repo)
    assert backups(world, ".rc")[0].read_text() == "original"
    assert not list(world.home.glob(".stow-backup.*"))


def test_two_backups_in_the_same_second_are_both_kept(world):
    plan, _ = plan_for(world)
    for content in ("first", "second"):
        (world.home / ".rc").write_text(content)
        stow.stow_with_backup(plan, [f"--target={world.home}", "pkg"], world.repo)
    assert sorted(p.read_text() for p in backups(world, ".rc")) == ["first", "second"]


def test_a_stow_failure_fails_but_still_backs_the_file_up(world):
    plan, _ = plan_for(world, Stower(stow_rc=1))
    (world.home / ".rc").write_text("original")
    assert not stow.stow_with_backup(plan, [f"--target={world.home}", "pkg"], world.repo)
    assert backups(world, ".rc")[0].read_text() == "original"


def test_a_failed_backup_fails_and_keeps_the_originals_staged(world):
    blocker = world.tmp / "blocker"
    blocker.write_text("")
    plan, _ = plan_for(world, backup_root=blocker / "backups")
    (world.home / ".rc").write_text("original")
    assert not stow.stow_with_backup(plan, [f"--target={world.home}", "pkg"], world.repo)
    assert next(world.home.glob(".stow-backup.*/.rc")).read_text() == "original"


def test_a_file_reached_through_a_symlink_outside_home_is_never_moved(world):
    external = world.tmp / "external"
    external.mkdir()
    (external / "f").write_text("external")
    (world.home / "link").symlink_to(external)
    plan, _ = plan_for(world, Stower(conflict="link/f"))
    stow.stow_with_backup(plan, [f"--target={world.home}", "pkg"], world.repo)
    assert (external / "f").read_text() == "external"


@pytest.mark.parametrize("conflict", ["../escape", "/etc/passwd", "a/../../b"])
def test_suspicious_conflict_paths_are_never_backed_up(world, conflict):
    plan, _ = plan_for(world, Stower(conflict=conflict))
    stow.stow_with_backup(plan, [f"--target={world.home}", "pkg"], world.repo)
    assert not list((world.tmp / "backups").glob("**/*"))


def test_rule033_without_force_a_blocked_stow_fails_with_a_hint_and_moves_nothing(world, capsys):
    stower = Stower(stow_rc=1)
    plan, _ = plan_for(world, stower, force=False)
    (world.home / ".rc").write_text("original")
    assert not stow.stow_with_backup(plan, [f"--target={world.home}", "pkg"], world.repo)
    assert "re-run with --force" in capsys.readouterr().err
    assert (world.home / ".rc").read_text() == "original"
    assert not list(world.home.glob(".stow-backup.*"))
    assert not any("--simulate" in argv for argv, _ in stower.calls)


def test_without_force_nothing_is_staged_or_simulated(world):
    plan, runner = plan_for(world, force=False)
    (world.home / ".rc").write_text("original")
    assert stow.stow_with_backup(plan, [f"--target={world.home}", "pkg"], world.repo)
    assert (world.home / ".rc").read_text() == "original"
    assert all("--simulate" not in argv for argv, _ in runner.calls)


def test_stow_runs_in_the_package_root(world):
    plan, runner = plan_for(world, force=False)
    stow.stow_with_backup(plan, ["pkg"], world.repo)
    assert runner.calls[0][1] == world.repo


def make_repo(world):
    for pkg, files in {"pkgA": [".rca"], "pkgB": [".rcb"], "pkgC": [".cfg/f"]}.items():
        for name in files:
            path = world.repo / pkg / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(pkg)


def test_only_packages_not_already_linked_are_reported(world):
    make_repo(world)
    (world.home / ".rca").symlink_to(world.repo / "pkgA/.rca")
    (world.home / ".cfg").symlink_to(world.repo / "pkgC/.cfg")
    (world.home / ".rcb").write_text("other")
    assert stow.pkgs_not_yet_linked(world.repo, world.home, ["pkgA", "pkgB", "pkgC"]) == ["pkgB"]


def test_an_empty_package_counts_as_not_linked(world):
    (world.repo / "empty").mkdir()
    assert stow.pkgs_not_yet_linked(world.repo, world.home, ["empty"]) == ["empty"]


def test_regex_escape_protects_literal_dots_and_brackets():
    assert stow.stow_regex_escape(".claude/CLAUDE.md") == r"\.claude/CLAUDE\.md"
    assert stow.stow_regex_escape("a[1](b)+c") == r"a\[1]\(b\)\+c"


def write_packages(path, *names):
    path.write_text("# comment\n\n" + "\n".join(names) + "\n")


def test_private_files_that_override_public_ones_are_ignored_by_the_public_stow(world):
    private = world.tmp / "private"
    (private / "claude/.claude").mkdir(parents=True)
    (private / "claude/.claude/CLAUDE.md").write_text("private")
    (private / "claude/.claude/extra.md").write_text("only private")
    write_packages(private / ".stow-packages", "claude")
    (world.repo / "claude/.claude").mkdir(parents=True)
    (world.repo / "claude/.claude/CLAUDE.md").write_text("public")
    plan, _ = plan_for(world, private=private)
    assert stow.overlay_override_ignores(plan) == [r"--ignore=\.claude/CLAUDE\.md"]


def test_the_common_stow_splits_folded_and_unfolded_packages_and_tracks_new_ones(world):
    make_repo(world)
    (world.repo / "gradle/.gradle").mkdir(parents=True)
    (world.repo / "gradle/.gradle/f").write_text("g")
    write_packages(world.repo / ".stow-packages", "pkgA", "gradle")
    plan, runner = plan_for(world, force=False)
    assert stow.stow_common_to_home(plan, ["--ignore=x"])
    unfolded, folded = runner.stow_calls()
    assert unfolded[:2] == ["--restow", "--no-folding"]
    assert unfolded[-1] == "pkgA"
    assert "--no-folding" not in folded
    assert folded[-1] == "gradle"
    assert "--ignore=x" in unfolded
    assert plan.changes.entries() == ["STOW_HOME:pkgA", "STOW_HOME:gradle"]


class FailsOnFolded(Stower):
    """Succeeds for the unfolded call and fails for the folded one."""

    def __call__(self, argv, **kwargs):
        self.stow_rc = 1 if argv[0] == "stow" and "--no-folding" not in argv and "--simulate" not in argv else 0
        return super().__call__(argv, **kwargs)


def test_packages_stowed_before_a_later_group_fails_are_still_tracked(world):
    make_repo(world)
    (world.repo / "gradle/.gradle").mkdir(parents=True)
    (world.repo / "gradle/.gradle/f").write_text("g")
    write_packages(world.repo / ".stow-packages", "pkgA", "gradle")
    plan, _ = plan_for(world, FailsOnFolded(), force=False)
    assert not stow.stow_common_to_home(plan, [])
    assert plan.changes.entries() == ["STOW_HOME:pkgA"]


def test_packages_linked_by_a_stow_whose_backup_then_fails_are_tracked(world):
    make_repo(world)
    write_packages(world.repo / ".stow-packages", "pkgA")
    blocker = world.tmp / "blocker"
    blocker.write_text("")
    plan, _ = plan_for(world, Stower(), backup_root=blocker / "backups")
    (world.home / ".rc").write_text("original")
    assert not stow.stow_common_to_home(plan, [])
    assert plan.changes.entries() == ["STOW_HOME:pkgA"]


def test_packages_a_failed_stow_never_linked_are_not_tracked(world):
    make_repo(world)
    write_packages(world.repo / ".stow-packages", "pkgA")
    plan, _ = plan_for(world, Stower(stow_rc=1), force=False)
    assert not stow.stow_common_to_home(plan, [])
    assert plan.changes.entries() == []


def test_a_missing_stow_packages_file_is_skipped(world):
    plan, runner = plan_for(world)
    assert stow.stow_common_to_home(plan, [])
    assert runner.calls == []


def test_an_unfolded_package_over_the_file_limit_is_refused(world, monkeypatch):
    monkeypatch.setattr(stow, "UNFOLD_LIMIT", 2)
    for n in range(3):
        path = world.repo / "big" / f"f{n}"
        path.parent.mkdir(exist_ok=True)
        path.write_text("")
    write_packages(world.repo / ".stow-packages", "big")
    plan, runner = plan_for(world, force=False)
    assert not stow.stow_common_to_home(plan, [])
    assert runner.calls == []


def test_a_dry_run_stows_and_tracks_nothing(world):
    make_repo(world)
    write_packages(world.repo / ".stow-packages", "pkgA")
    plan, runner = plan_for(world, dry_run=True)
    assert stow.configure_dotfiles(plan)
    assert runner.calls == []
    assert plan.changes.entries() == []


def test_the_private_overlay_replaces_a_public_symlink_and_tracks_its_packages(world):
    private = world.tmp / "private"
    (private / "claude/.claude").mkdir(parents=True)
    (private / "claude/.claude/CLAUDE.md").write_text("private")
    write_packages(private / ".stow-packages", "claude")
    (world.repo / "claude/.claude").mkdir(parents=True)
    public = world.repo / "claude/.claude/CLAUDE.md"
    public.write_text("public")
    target = world.home / ".claude/CLAUDE.md"
    target.parent.mkdir()
    target.symlink_to(public)
    plan, runner = plan_for(world, private=private, force=False)
    assert stow.stow_overlay_to_home(plan)
    assert target.resolve() == (private / "claude/.claude/CLAUDE.md").resolve()
    assert runner.stow_calls() == [["--restow", "--no-folding", "--ignore=__pycache__", f"--target={world.home}", "--verbose=1", "claude"]]
    assert runner.calls[0][1] == private
    assert plan.changes.entries() == ["STOW_PRIVATE:claude"]


def test_a_listed_overlay_package_without_a_directory_is_skipped_with_a_warning(world, capsys):
    private = world.tmp / "private"
    (private / "claude/.claude").mkdir(parents=True)
    (private / "claude/.claude/CLAUDE.md").write_text("private")
    write_packages(private / ".stow-packages", "claude", "local")
    plan, runner = plan_for(world, private=private, force=False)
    assert stow.stow_overlay_to_home(plan)
    assert runner.stow_calls()[0][-1] == "claude"
    assert "local" not in runner.stow_calls()[0]
    assert "Overlay package 'local'" in capsys.readouterr().out


def test_a_non_repo_symlink_at_a_private_path_is_left_alone(world):
    private = world.tmp / "private"
    (private / "local/.local").mkdir(parents=True)
    (private / "local/.local/tool").write_text("private")
    write_packages(private / ".stow-packages", "local")
    elsewhere = world.tmp / "elsewhere"
    elsewhere.write_text("")
    target = world.home / ".local/tool"
    target.parent.mkdir()
    target.symlink_to(elsewhere)
    plan, _ = plan_for(world, private=private, force=False)
    stow.stow_overlay_to_home(plan)
    assert target.is_symlink()


def preset_scoped_overlay(world):
    private = world.tmp / "private"
    for pkg in ("claude", "claude-collibra"):
        (private / pkg / ".claude").mkdir(parents=True)
        (private / pkg / ".claude" / f"{pkg}.md").write_text(pkg)
    write_packages(private / ".stow-packages", "claude")
    write_packages(private / ".stow-packages.work", "claude-collibra")
    return private


def test_a_preset_scoped_package_is_stowed_only_for_that_preset(world):
    private = preset_scoped_overlay(world)
    plan, runner = plan_for(world, private=private, force=False, preset="work")
    assert stow.stow_overlay_to_home(plan)
    assert runner.stow_calls() == [
        ["--restow", "--no-folding", "--ignore=__pycache__", f"--target={world.home}", "--verbose=1", "claude", "claude-collibra"]
    ]


def test_other_presets_skip_the_scoped_package(world):
    private = preset_scoped_overlay(world)
    plan, runner = plan_for(world, private=private, force=False, preset="homelab")
    assert stow.stow_overlay_to_home(plan)
    assert runner.stow_calls() == [
        ["--restow", "--no-folding", "--ignore=__pycache__", f"--target={world.home}", "--verbose=1", "claude"],
    ]
    assert plan.changes.entries() == ["STOW_PRIVATE:claude"]


def test_other_presets_unstow_the_scoped_package_before_any_stow(world):
    make_repo(world)
    write_packages(world.repo / ".stow-packages", "pkgA")
    private = preset_scoped_overlay(world)
    plan, runner = plan_for(world, private=private, force=False, preset="homelab")
    assert stow.configure_dotfiles(plan)
    first, *rest = runner.stow_calls()
    assert first == ["--delete", f"--target={world.home}", "--verbose=1", "claude-collibra"]
    assert all("--restow" in call for call in rest)


def test_a_scoped_package_without_a_directory_does_not_reach_the_unstow(world):
    private = preset_scoped_overlay(world)
    write_packages(private / ".stow-packages.work", "claude-collibra", "local")
    plan, runner = plan_for(world, private=private, force=False, preset="homelab")
    stow.unstow_other_preset_packages(plan)
    assert runner.stow_calls() == [["--delete", f"--target={world.home}", "--verbose=1", "claude-collibra"]]


def test_unstowing_a_linked_package_records_its_undo(world):
    private = preset_scoped_overlay(world)
    link = world.home / ".claude/claude-collibra.md"
    link.parent.mkdir(parents=True)
    link.symlink_to(private / "claude-collibra/.claude/claude-collibra.md")
    plan, _ = plan_for(world, private=private, force=False, preset="homelab")
    stow.unstow_other_preset_packages(plan)
    assert plan.changes.entries() == ["UNSTOW_PRIVATE:claude-collibra"]


def test_a_partially_linked_package_still_records_its_undo(world):
    private = preset_scoped_overlay(world)
    extra = private / "claude-collibra/.claude/zz.md"
    extra.write_text("z")
    link = world.home / ".claude/zz.md"
    link.parent.mkdir(parents=True)
    link.symlink_to(extra)
    plan, _ = plan_for(world, private=private, force=False, preset="homelab")
    stow.unstow_other_preset_packages(plan)
    assert plan.changes.entries() == ["UNSTOW_PRIVATE:claude-collibra"]


def test_unstowing_a_package_that_was_never_linked_records_nothing(world):
    private = preset_scoped_overlay(world)
    plan, _ = plan_for(world, private=private, force=False, preset="homelab")
    stow.unstow_other_preset_packages(plan)
    assert plan.changes.entries() == []


def test_a_dry_run_does_not_unstow_the_scoped_package(world):
    private = preset_scoped_overlay(world)
    plan, runner = plan_for(world, private=private, force=False, preset="personal", dry_run=True)
    stow.unstow_other_preset_packages(plan)
    assert runner.stow_calls() == []


def test_a_package_listed_for_every_preset_is_never_unstowed(world):
    private = preset_scoped_overlay(world)
    write_packages(private / ".stow-packages", "claude", "claude-collibra")
    plan, runner = plan_for(world, private=private, force=False, preset="homelab")
    stow.unstow_other_preset_packages(plan)
    assert runner.stow_calls() == []


def test_a_failed_unstow_warns_and_does_not_fail_the_step(world):
    private = preset_scoped_overlay(world)

    class FailsDelete(Stower):
        def __call__(self, argv, **kwargs):
            if "--delete" in argv:
                self.calls.append((list(argv), kwargs.get("cwd")))
                return SimpleNamespace(returncode=1, stdout="", stderr="cannot unstow")
            return super().__call__(argv, **kwargs)

    plan, _ = plan_for(world, FailsDelete(), private=private, force=False, preset="homelab")
    stow.unstow_other_preset_packages(plan)
    assert stow.stow_overlay_to_home(plan)


def test_the_public_stow_ignores_files_a_scoped_package_overrides_only_for_its_preset(world):
    private = preset_scoped_overlay(world)
    (world.repo / "claude-collibra/.claude").mkdir(parents=True)
    (world.repo / "claude-collibra/.claude/claude-collibra.md").write_text("public")
    work, _ = plan_for(world, private=private, preset="work")
    other, _ = plan_for(world, private=private, preset="homelab")
    assert stow.overlay_override_ignores(work) == [r"--ignore=\.claude/claude-collibra\.md"]
    assert stow.overlay_override_ignores(other) == []


def test_no_overlay_root_means_no_private_stow(world):
    plan, runner = plan_for(world)
    assert stow.stow_overlay_to_home(plan)
    assert runner.calls == []


def test_a_failed_common_stow_stops_the_dotfiles_step(world):
    make_repo(world)
    write_packages(world.repo / ".stow-packages", "pkgA")
    plan, runner = plan_for(world, Stower(stow_rc=1), force=False)
    assert not stow.configure_dotfiles(plan)
    assert not any(argv[0] == "git" for argv, _ in runner.calls)
    assert plan.changes.entries() == []


def test_git_hooks_path_is_set_after_a_successful_stow(world):
    make_repo(world)
    (world.repo / ".git").mkdir()
    write_packages(world.repo / ".stow-packages", "pkgA")
    plan, runner = plan_for(world, force=False)
    assert stow.configure_dotfiles(plan)
    assert (["git", "config", "--local", "core.hooksPath", ".githooks"], world.repo) in runner.calls


def test_a_failed_git_config_fails_the_step(world):
    (world.repo / ".git").mkdir()
    plan, _ = plan_for(world, Stower(git_rc=1), force=False)
    assert not stow.configure_git_hooks(plan)


def test_a_directory_that_is_not_a_git_checkout_skips_the_hooks_path(world):
    plan, runner = plan_for(world, Stower(git_rc=1), force=False)
    assert stow.configure_git_hooks(plan)
    assert runner.calls == []


def test_a_worktree_with_a_git_file_still_gets_the_hooks_path(world):
    (world.repo / ".git").write_text("gitdir: /elsewhere\n")
    plan, runner = plan_for(world, force=False)
    assert stow.configure_git_hooks(plan)
    assert len(runner.calls) == 1
