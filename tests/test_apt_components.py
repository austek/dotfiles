import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from dotfiles_setup import apt_components as ac
from dotfiles_setup import apt_official_sources as aos
from dotfiles_setup import config_plans, system_check, tools
from dotfiles_setup import install_flow as flow
from dotfiles_setup import system_steps as ss
from dotfiles_setup.log import Logger
from dotfiles_setup.rollback import RollbackContext, RollbackLog, perform_rollback

ENABLE = ["sudo", "add-apt-repository", "-y", "--no-update", "--component", "multiverse"]
QUERY = list(ac.LIST_OFFICIAL)
UBUNTU = "/etc/apt/sources.list.d/ubuntu.sources"
LEGACY = "/etc/apt/sources.list"
ARCHIVE = "http://archive.ubuntu.com/ubuntu/"
SECURITY = "http://security.ubuntu.com/ubuntu/"


def source(suite, *components, uri=ARCHIVE, file=UBUNTU):
    return {"file": file, "uri": uri, "suite": suite, "components": list(components)}


def with_multiverse(sources):
    return [{**row, "components": [*row["components"], "multiverse"]} for row in sources]


MAIN_ONLY = [source("noble", "main"), source("noble-updates", "main")]
VENDOR = "/etc/apt/sources.list.d/docker.sources"


def listing(sources):
    return json.dumps({"official": sources, "files": sorted({row["file"] for row in sources} | {VENDOR})})


class Machine:
    """Answers the sources query from `sources` plus a VENDOR file; an enable replaces them with `after`."""

    def __init__(self, sources=MAIN_ONLY, after=None, query_status=0, enable_status=0, backup_status=0):
        self.commands = []
        self.listing = listing(sources)
        self.after = listing(with_multiverse(sources) if after is None else after)
        self.query_status = query_status
        self.enable_status = enable_status
        self.backup_status = backup_status

    def __call__(self, argv, **kwargs):
        self.commands.append(list(argv))
        if argv == QUERY:
            return SimpleNamespace(returncode=self.query_status, stdout=self.listing, stderr="")
        if argv[:3] == ["sudo", "cp", "-a"]:
            return self._copy(argv[4])
        if argv == ENABLE and self.enable_status == 0:
            self.listing = self.after
        return SimpleNamespace(returncode=self.enable_status if argv == ENABLE else 0, stdout="", stderr="")

    def _copy(self, backup):
        if self.backup_status == 0:
            Path(backup).write_text("")
        return SimpleNamespace(returncode=self.backup_status, stdout="", stderr="")


@pytest.fixture(autouse=True)
def backup_root(tmp_path, monkeypatch):
    root = tmp_path / "backups"
    root.mkdir()
    monkeypatch.setattr(ac, "BACKUP_ROOT", root)
    return root


def make(tmp_path, machine, packages=("mbrola",), dry_run=False):
    t = tools.Tooling(Logger(dry_run=dry_run, verbosity=1), tmp_path, run=machine)
    return ss.SystemContext(t, tmp_path / "repo", frozenset(packages), RollbackLog(tmp_path / "rollback.log"))


def backups(ctx):
    return [entry for entry in ctx.changes.entries() if entry.startswith("FILE_BACKUP:")]


@pytest.mark.parametrize("package", sorted(ac.MULTIVERSE_PACKAGES))
def test_a_wanted_multiverse_package_needs_the_component(tmp_path, package):
    assert ac.pending(make(tmp_path, Machine(), packages=[package]))


def test_nothing_is_pending_without_a_multiverse_package(tmp_path):
    machine = Machine()
    assert not ac.pending(make(tmp_path, machine, packages=["htop"]))
    assert ac.enable_multiverse(make(tmp_path, machine, packages=["htop"]))
    assert machine.commands == []


def test_nothing_is_pending_when_every_official_suite_has_the_component(tmp_path):
    assert not ac.pending(make(tmp_path, Machine(sources=with_multiverse(MAIN_ONLY))))


def test_a_main_only_official_suite_is_pending(tmp_path):
    assert ac.pending(make(tmp_path, Machine(sources=[source("noble", "main")])))


def test_a_suite_without_the_component_is_pending_when_another_suite_has_it(tmp_path):
    sources = [source("noble", "main", "universe"), source("noble-security", "main", "multiverse", uri=SECURITY)]
    assert ac.pending(make(tmp_path, Machine(sources=sources)))


def test_a_suite_split_over_entries_counts_as_one(tmp_path):
    sources = [source("noble", "main"), source("noble", "multiverse", file=LEGACY)]
    assert not ac.pending(make(tmp_path, Machine(sources=sources)))


def test_no_official_sources_means_nothing_to_enable(tmp_path):
    assert not ac.pending(make(tmp_path, Machine(sources=[])))


def test_the_query_reads_official_sources_with_the_system_python(tmp_path):
    machine = Machine()
    ac.pending(make(tmp_path, machine))
    assert machine.commands == [["/usr/bin/python3", "-I", aos.__file__]]


class Unreadable(Machine):
    def __init__(self, status, listing):
        super().__init__(query_status=status)
        self.listing = listing


UNREADABLE = [
    Unreadable(1, ""), Unreadable(0, "not json"), Unreadable(0, '{"official": [{"file": "x"}], "files": []}'),
    Unreadable(0, json.dumps(MAIN_ONLY)),
]
UNREADABLE_IDS = ["failed", "garbled", "incomplete", "list"]


@pytest.mark.parametrize("machine", UNREADABLE, ids=UNREADABLE_IDS)
def test_an_unreadable_query_is_pending_so_the_step_runs_and_reports_it(tmp_path, machine):
    assert ac.pending(make(tmp_path, machine))


@pytest.mark.parametrize("machine", UNREADABLE, ids=UNREADABLE_IDS)
def test_an_unreadable_query_stops_the_step_without_changes(tmp_path, capsys, machine):
    ctx = make(tmp_path, machine)
    assert not ac.enable_multiverse(ctx)
    assert ENABLE not in machine.commands
    assert not ctx.changes.has_entries()
    output = capsys.readouterr()
    assert "Cannot read apt's official sources" in output.out + output.err


def test_enabling_backs_up_every_sources_file_before_the_add(tmp_path, backup_root):
    machine = Machine(sources=[*MAIN_ONLY, source("noble-security", "main", uri=SECURITY, file=LEGACY)])
    ctx = make(tmp_path, machine)
    assert ac.enable_multiverse(ctx)
    copies = [command for command in machine.commands if command[:3] == ["sudo", "cp", "-a"]]
    assert [command[3] for command in copies] == [LEGACY, VENDOR, UBUNTU]
    assert machine.commands.index(copies[-1]) < machine.commands.index(ENABLE)
    assert backups(ctx) == [f"FILE_BACKUP:{command[4]}|{command[3]}" for command in copies]
    assert all(command[4].startswith(f"{backup_root}/") for command in copies)


def test_backups_of_files_sharing_a_name_do_not_collide(tmp_path):
    other = "/etc/apt/sources.list.d/sources.list"
    ctx = make(tmp_path, Machine(sources=[source("noble", "main", file=LEGACY), source("noble-updates", "main", file=other)]))
    assert ac.enable_multiverse(ctx)
    names = [entry.removeprefix("FILE_BACKUP:").partition("|")[0] for entry in backups(ctx)]
    assert len(set(names)) == len(names) == 3


def test_enabling_where_a_suite_already_had_the_component_still_records_rollback(tmp_path):
    sources = [source("noble", "main"), source("noble-security", "main", "multiverse", uri=SECURITY)]
    ctx = make(tmp_path, Machine(sources=sources))
    assert ac.enable_multiverse(ctx)
    assert [entry.partition("|")[2] for entry in backups(ctx)] == [VENDOR, UBUNTU]


class FailsAfterEnable(Machine):
    def __call__(self, argv, **kwargs):
        done = super().__call__(argv, **kwargs)
        if argv == QUERY and ENABLE in self.commands:
            return SimpleNamespace(returncode=100, stdout="", stderr="")
        return done


def test_an_unreadable_query_after_the_enable_stops_the_run_with_rollback_recorded(tmp_path):
    ctx = make(tmp_path, FailsAfterEnable())
    assert not ac.enable_multiverse(ctx)
    assert backups(ctx)


def test_an_enable_that_changes_nothing_stops_the_run(tmp_path, capsys):
    ctx = make(tmp_path, Machine(after=MAIN_ONLY))
    assert not ac.enable_multiverse(ctx)
    output = capsys.readouterr()
    assert "enable it by hand" in output.out + output.err


def test_a_failed_enable_stops_the_run(tmp_path):
    assert not ac.enable_multiverse(make(tmp_path, Machine(enable_status=1)))


def test_a_failed_backup_stops_before_the_add(tmp_path):
    machine = Machine(backup_status=1)
    ctx = make(tmp_path, machine)
    assert not ac.enable_multiverse(ctx)
    assert ENABLE not in machine.commands
    assert not ctx.changes.has_entries()


def test_a_dry_run_only_reports(tmp_path, capsys):
    machine = Machine()
    assert ac.enable_multiverse(make(tmp_path, machine, dry_run=True))
    assert machine.commands == [QUERY]
    assert "Would enable the multiverse apt component" in capsys.readouterr().out


def test_rollback_restores_the_backed_up_sources(tmp_path):
    machine = Machine()
    ctx = make(tmp_path, machine)
    assert ac.enable_multiverse(ctx)
    restores = [entry.removeprefix("FILE_BACKUP:").split("|") for entry in backups(ctx)]
    perform_rollback(RollbackContext(ctx.t, ctx.changes, ctx.dotfiles_dir, None))
    assert all(["sudo", "mv", backup, original] in machine.commands for backup, original in restores)
    assert {original for _, original in restores} == {VENDOR, UBUNTU}


@pytest.mark.parametrize(("sources", "needs_sudo"), [(MAIN_ONLY, True), (with_multiverse(MAIN_ONLY), False)])
def test_the_plan_row_and_stage_reason_follow_the_pending_check(tmp_path, sources, needs_sudo):
    ctx = make(tmp_path, Machine(sources=sources))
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


def entry(kind="deb", disabled=False, file=UBUNTU):
    return SimpleNamespace(type=kind, disabled=disabled, file=file, uri=ARCHIVE, dist="noble", comps=["main"])


def test_the_helper_describes_enabled_binary_official_entries_and_every_loaded_file():
    official = [entry(), entry(kind="deb-src"), entry(disabled=True)]
    described = json.loads(aos.describe(official, [*official, entry(file=VENDOR), entry(file=VENDOR)]))
    assert described == {"official": [source("noble", "main")], "files": [VENDOR, UBUNTU]}


def _ubuntu_codename():
    release = Path("/etc/os-release")
    fields = dict(line.split("=", 1) for line in release.read_text().splitlines() if "=" in line) if release.is_file() else {}
    return fields.get("VERSION_CODENAME", "").strip('"') if fields.get("ID") == "ubuntu" else ""


def _system_python_has_apt():
    python = shutil.which("python3", path="/usr/bin")
    return python is not None and subprocess.run([python, "-I", "-c", "import aptsources"], check=False).returncode == 0


@pytest.mark.skipif(not (_ubuntu_codename() and _system_python_has_apt()), reason="needs Ubuntu with python3-apt")
def test_the_helper_lists_main_only_archive_suites_and_skips_other_repositories(tmp_path):
    codename = _ubuntu_codename()
    parts = tmp_path / "etc" / "sources.list.d"
    parts.mkdir(parents=True)
    (tmp_path / "etc" / "sources.list").write_text("")
    (parts / "ubuntu.sources").write_text(f"Types: deb\nURIs: {ARCHIVE}\nSuites: {codename}\nComponents: main\n")
    (parts / "other.sources").write_text(
        f"Types: deb\nURIs: https://ppa.launchpadcontent.net/o/n/ubuntu/\nSuites: {codename}\nComponents: main\n\n"
        f"Types: deb\nURIs: https://apt.releases.hashicorp.com\nSuites: {codename}\nComponents: main\n"
    )
    config = tmp_path / "apt.conf"
    config.write_text(f'Dir::Etc "{tmp_path}/etc/";\n')
    done = subprocess.run(
        list(ac.LIST_OFFICIAL), capture_output=True, text=True, check=True, env={"APT_CONFIG": str(config)}
    )
    assert json.loads(done.stdout) == {
        "official": [source(codename, "main", file=str(parts / "ubuntu.sources"))],
        "files": [str(parts / "other.sources"), str(parts / "ubuntu.sources")],
    }
