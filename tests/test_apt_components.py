from types import SimpleNamespace

import pytest
from dotfiles_setup import apt_components as ac
from dotfiles_setup import config_plans, system_check, tools
from dotfiles_setup import install_flow as flow
from dotfiles_setup import system_steps as ss
from dotfiles_setup.log import Logger
from dotfiles_setup.rollback import RollbackContext, RollbackLog, perform_rollback

ENABLE = ["sudo", "add-apt-repository", "-y", "--no-update", "--component", "multiverse"]
RELEASE = "http://archive.ubuntu.com/ubuntu/dists/noble/"
UPDATES = "http://archive.ubuntu.com/ubuntu/dists/noble-updates/"
PPA = "https://ppa.launchpadcontent.net/owner/name/ubuntu/dists/noble/"
DOCKER = "https://download.docker.com/linux/ubuntu/dists/noble/"


def listing(*rows):
    return "".join(f"{base_uri} {component}\n" for base_uri, component in rows)


WITHOUT_MULTIVERSE = listing((RELEASE, "main"), (RELEASE, "universe"))
ADDS_MULTIVERSE = listing((RELEASE, "multiverse"))


class Machine:
    def __init__(self, components=WITHOUT_MULTIVERSE, query_status=0, enable_status=0, adds=ADDS_MULTIVERSE):
        self.commands = []
        self.components = components
        self.query_status = query_status
        self.enable_status = enable_status
        self.adds = adds

    def __call__(self, argv, **kwargs):
        self.commands.append(list(argv))
        if argv[:2] == ["apt-get", "indextargets"]:
            return SimpleNamespace(returncode=self.query_status, stdout=self.components, stderr="")
        if argv == ENABLE and self.enable_status == 0:
            self.components += self.adds
        return SimpleNamespace(returncode=self.enable_status, stdout="", stderr="")


def make(tmp_path, machine, packages=("mbrola",), dry_run=False):
    t = tools.Tooling(Logger(dry_run=dry_run, verbosity=1), tmp_path, run=machine)
    return ss.SystemContext(t, tmp_path / "repo", frozenset(packages), RollbackLog(tmp_path / "rollback.log"))


@pytest.mark.parametrize("package", sorted(ac.MULTIVERSE_PACKAGES))
def test_a_wanted_multiverse_package_needs_the_component(tmp_path, package):
    assert ac.pending(make(tmp_path, Machine(), packages=[package]))


def test_nothing_is_pending_without_a_multiverse_package(tmp_path):
    machine = Machine()
    assert not ac.pending(make(tmp_path, machine, packages=["htop"]))
    assert machine.commands == []


def test_nothing_is_pending_when_the_component_is_enabled(tmp_path):
    assert not ac.pending(make(tmp_path, Machine(components=listing((RELEASE, "main"), (RELEASE, "multiverse")))))


def test_a_suite_without_the_component_is_pending_when_another_suite_has_it(tmp_path):
    components = listing((RELEASE, "universe"), (UPDATES, "universe"), (UPDATES, "multiverse"))
    assert ac.pending(make(tmp_path, Machine(components=components)))


def test_repositories_outside_the_ubuntu_archive_are_not_checked(tmp_path):
    components = listing((RELEASE, "universe"), (RELEASE, "multiverse"), (PPA, "main"), (DOCKER, "stable"))
    assert not ac.pending(make(tmp_path, Machine(components=components)))


def test_enabling_covers_every_archive_suite(tmp_path):
    machine = Machine(
        components=listing((RELEASE, "universe"), (UPDATES, "universe"), (UPDATES, "multiverse")),
        adds=listing((RELEASE, "multiverse")),
    )
    assert ac.enable_multiverse(make(tmp_path, machine))


def test_enabling_where_a_suite_already_had_the_component_records_no_rollback(tmp_path):
    machine = Machine(components=listing((RELEASE, "universe"), (UPDATES, "universe"), (UPDATES, "multiverse")))
    ctx = make(tmp_path, machine)
    assert ac.enable_multiverse(ctx)
    assert not ctx.changes.has_entries()


class FailsAfterEnable(Machine):
    def __call__(self, argv, **kwargs):
        done = super().__call__(argv, **kwargs)
        if argv[:2] == ["apt-get", "indextargets"] and ENABLE in self.commands:
            return SimpleNamespace(returncode=100, stdout="", stderr="")
        return done


def test_an_unreadable_source_list_after_the_enable_stops_the_run(tmp_path):
    ctx = make(tmp_path, FailsAfterEnable())
    assert not ac.enable_multiverse(ctx)
    assert not ctx.changes.has_entries()


@pytest.mark.parametrize("machine", [Machine(query_status=100), Machine(components="")], ids=["failed", "empty"])
def test_an_unreadable_source_list_changes_nothing(tmp_path, machine):
    assert not ac.pending(make(tmp_path, machine))


def test_enabling_records_a_rollback_entry(tmp_path):
    machine = Machine()
    ctx = make(tmp_path, machine)
    assert ac.enable_multiverse(ctx)
    assert ENABLE in machine.commands
    assert ctx.changes.entries() == ["APT_COMPONENT_ENABLED:multiverse"]


def test_the_source_query_includes_sources_without_downloaded_indexes(tmp_path):
    machine = Machine()
    ac.pending(make(tmp_path, machine))
    assert machine.commands == [
        ["apt-get", "indextargets", "--no-release-info", "--format", "$(BASE_URI) $(COMPONENT)", "Created-By: Packages"]
    ]


def test_an_enable_that_changes_nothing_stops_the_run_and_records_nothing(tmp_path, capsys):
    ctx = make(tmp_path, Machine(adds=""))
    assert not ac.enable_multiverse(ctx)
    assert not ctx.changes.has_entries()
    output = capsys.readouterr()
    assert "enable it by hand" in output.out + output.err


def test_a_failed_enable_stops_the_run_and_records_nothing(tmp_path):
    ctx = make(tmp_path, Machine(enable_status=1))
    assert not ac.enable_multiverse(ctx)
    assert not ctx.changes.has_entries()


def test_a_dry_run_only_reports(tmp_path, capsys):
    machine = Machine()
    assert ac.enable_multiverse(make(tmp_path, machine, dry_run=True))
    assert ENABLE not in machine.commands
    assert "Would enable the multiverse apt component" in capsys.readouterr().out


def test_rollback_disables_the_component(tmp_path):
    machine = Machine()
    ctx = make(tmp_path, machine)
    ctx.track("APT_COMPONENT_ENABLED:multiverse")
    perform_rollback(RollbackContext(ctx.t, ctx.changes, ctx.dotfiles_dir, None))
    assert ["sudo", "add-apt-repository", "-y", "--no-update", "--remove", "--component", "multiverse"] in machine.commands


@pytest.mark.parametrize(("components", "needs_sudo"), [
        (listing((RELEASE, "universe")), True),
        (listing((RELEASE, "universe"), (RELEASE, "multiverse")), False),
    ],
)
def test_the_plan_row_and_stage_reason_follow_the_pending_check(tmp_path, components, needs_sudo):
    ctx = make(tmp_path, Machine(components=components))
    plan = config_plans.components_row(ctx, "auto")
    assert bool(plan.change) == needs_sudo
    assert plan.reason == (system_check.COMPONENT_REASON if needs_sudo else None)
    assert (system_check.COMPONENT_REASON in system_check.system_stage_reasons(ctx, plans=(plan,))) == needs_sudo


def test_no_system_plans_no_component_work(tmp_path):
    machine = Machine()
    plan = config_plans.components_row(make(tmp_path, machine), "never")
    assert not plan.change
    assert machine.commands == []


def test_the_component_is_enabled_before_the_package_step(tmp_path):
    ctx = make(tmp_path, Machine())
    inputs = flow.FlowInputs(ctx.t, ctx.dotfiles_dir, "homelab", ctx.packages, None, False, "s")
    names = [name for name, _ in flow.build_steps(inputs, ctx.packages, ctx.changes)]
    assert names.index("install_core_deps") < names.index("enable_apt_components") < names.index("install_packages")
    assert "enable_apt_components" in flow.SYSTEM_STEPS
