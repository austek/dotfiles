from types import SimpleNamespace

from dotfiles_setup import removals
from dotfiles_setup.log import Logger
from dotfiles_setup.rollback import RollbackLog
from dotfiles_setup.system_steps import SystemContext
from dotfiles_setup.tooling import Tooling


class Machine:
    def __init__(
        self, simulations=None, failing=(), installed_apt=(), installed_flatpak=(), simulation_code=0,
        simulation_stderr="",
    ):
        self.commands = []
        self.simulation_code = simulation_code
        self.simulation_stderr = simulation_stderr
        self.simulations = simulations or {}
        self.failing = tuple(failing)
        self.installed_apt = installed_apt
        self.installed_flatpak = set(installed_flatpak)

    def __call__(self, argv, **kwargs):
        self.commands.append(list(argv))
        if argv[:3] == ["apt-get", "-s", "remove"]:
            return SimpleNamespace(
                returncode=self.simulation_code, stdout=self.simulations.get(argv[-1], ""), stderr=self.simulation_stderr,
            )
        if argv[0] == "dpkg-query":
            listing = "".join(f"ii  {name}\n" for name in self.installed_apt)
            return SimpleNamespace(returncode=0, stdout=listing, stderr="")
        if argv[:3] == ["flatpak", "info", "--user"]:
            return SimpleNamespace(returncode=0 if argv[3] in self.installed_flatpak else 1, stdout="", stderr="")
        failed = any(argv[: len(p)] == list(p) for p in self.failing)
        return SimpleNamespace(returncode=1 if failed else 0, stdout="", stderr="")

    def ran(self, *prefix):
        return any(c[: len(prefix)] == list(prefix) for c in self.commands)

    def index(self, *prefix):
        return next(i for i, c in enumerate(self.commands) if c[: len(prefix)] == list(prefix))


class Capture(Logger):
    def __init__(self):
        super().__init__(dry_run=False, verbosity=1)
        self.warnings = []

    def warn(self, message):
        self.warnings.append(message)


def tooling(tmp_path, machine, logger=None):
    return Tooling(logger or Logger(dry_run=False, verbosity=1), tmp_path, run=machine)


def system_context(tmp_path, machine, logger=None):
    log = RollbackLog(tmp_path / "rollback.log")
    return SystemContext(tooling(tmp_path, machine, logger), tmp_path, [], log)


def test_rule004_split_routes_by_prefix_and_custom():
    split = removals.split_removals(["vim", "flatpak:com.slack.Slack", "sdkman", "htop"])
    assert split == removals.Split(apt=("vim", "htop"), flatpak=("com.slack.Slack",), manual=("sdkman",))


def test_installed_only_filters_apt_and_flatpak(tmp_path):
    machine = Machine(installed_apt=["vim"], installed_flatpak=["com.a.A"])
    split = removals.Split(apt=("vim", "emacs"), flatpak=("com.a.A", "com.b.B"), manual=("x",))
    kept = removals.installed_only(tooling(tmp_path, machine), split)
    assert kept == removals.Split(apt=("vim",), flatpak=("com.a.A",), manual=("x",))


def test_dpkg_name_uses_repo_basename():
    assert removals.dpkg_name("github:derailed/k9s") == "k9s"
    assert removals.dpkg_name("vim") == "vim"
    assert removals.dpkg_name("slack-desktop") == "slack-desktop"


def test_dpkg_name_prefers_a_listed_override():
    assert removals.dpkg_name("github:stablyai/orca") == "orca-ide"


def test_dropped_orca_pin_removes_the_orca_ide_package(tmp_path):
    machine = Machine(installed_apt=["orca-ide"], simulations={"orca-ide": "Remv orca-ide [1.4.310]\n"})
    kept = removals.installed_only(tooling(tmp_path, machine), removals.split_removals(["github:stablyai/orca"]))
    assert kept.apt == ("orca-ide",)
    ctx = system_context(tmp_path, machine)
    assert removals.remove_apt(ctx, kept.apt, deb_names=frozenset(kept.apt)) == ["orca-ide"]
    assert removals.entries_for(kept, ["orca-ide"]) == ["github:stablyai/orca"]


def test_rule004_split_routes_debs_pins_and_manual_custom_entries():
    split = removals.split_removals(["github:derailed/k9s", "nvm", "zoom", "vim"])
    assert split.apt == ("vim",)
    assert split.debs == ("github:derailed/k9s", "zoom")
    assert split.manual == ("nvm",)


def test_installed_custom_deb_is_removed_like_apt(tmp_path):
    machine = Machine(installed_apt=["zoom"], simulations={"zoom": "Remv zoom [4]\n"})
    split = removals.split_removals(["zoom"])
    kept = removals.installed_only(tooling(tmp_path, machine), split)
    assert kept.apt == ("zoom",)
    ctx = system_context(tmp_path, machine)
    assert removals.remove_apt(ctx, kept.apt, deb_names=frozenset(kept.apt)) == ["zoom"]
    assert machine.index("apt-get", "-s", "remove") < machine.index("sudo", "apt-get", "remove")
    assert ctx.changes.entries() == ["DEB_REMOVED:zoom"]


def test_uninstalled_dpkg_backed_custom_entry_is_dropped_silently(tmp_path):
    machine = Machine(installed_apt=["vim"])
    kept = removals.installed_only(tooling(tmp_path, machine), removals.split_removals(["zoom", "vim"]))
    assert kept.apt == ("vim",)
    assert kept.debs == ()
    assert kept.manual == ()


def test_other_custom_entries_stay_manual_even_when_dpkg_has_the_name(tmp_path):
    machine = Machine(installed_apt=["nvm"])
    kept = removals.installed_only(tooling(tmp_path, machine), removals.split_removals(["nvm"]))
    assert kept == removals.Split(apt=(), flatpak=(), manual=("nvm",))


def test_pin_with_a_differing_dpkg_name_is_dropped_silently(tmp_path):
    machine = Machine(installed_apt=["other"])
    split = removals.split_removals(["github:derailed/k9s"])
    kept = removals.installed_only(tooling(tmp_path, machine), split)
    assert kept == removals.Split(apt=(), flatpak=(), manual=())


def test_dropped_pin_removes_its_package(tmp_path):
    machine = Machine(installed_apt=["k9s"], simulations={"k9s": "Remv k9s [0.51]\n"})
    split = removals.split_removals(["github:derailed/k9s"])
    kept = removals.installed_only(tooling(tmp_path, machine), split)
    assert kept.apt == ("k9s",)
    ctx = system_context(tmp_path, machine)
    assert removals.remove_apt(ctx, kept.apt, deb_names=frozenset(kept.apt)) == ["k9s"]
    assert ctx.changes.entries() == ["DEB_REMOVED:k9s"]
    assert removals.entries_for(kept, ["k9s"]) == ["github:derailed/k9s"]


def test_entries_for_leaves_plain_apt_names_alone():
    split = removals.Split(apt=("vim", "k9s"), flatpak=(), manual=(), debs=("github:derailed/k9s",))
    assert removals.entries_for(split, ["vim", "k9s"]) == ["vim", "github:derailed/k9s"]


def test_rule005_remove_apt_runs_after_clean_simulation(tmp_path):
    machine = Machine(simulations={"slack-desktop": "Remv slack-desktop [4.0]\n"})
    ctx = system_context(tmp_path, machine)
    assert removals.remove_apt(ctx, ["slack-desktop"]) == ["slack-desktop"]
    assert machine.ran("sudo", "apt-get", "remove", "-y", "slack-desktop")
    assert not machine.ran("sudo", "apt-get", "autoremove")


def test_rule005_remove_apt_skips_when_simulation_cascades(tmp_path):
    machine = Machine(simulations={"slack-desktop": "Remv slack-desktop [4.0]\nRemv libfoo [1.0]\n"})
    logger = Capture()
    ctx = system_context(tmp_path, machine, logger)
    assert removals.remove_apt(ctx, ["slack-desktop"]) == []
    assert not machine.ran("sudo", "apt-get", "remove")
    assert any("libfoo" in warning for warning in logger.warnings)


def test_remove_apt_skips_when_simulation_fails(tmp_path):
    machine = Machine(simulations={"vim": "Remv vim [1]\n"}, simulation_code=100)
    logger = Capture()
    ctx = system_context(tmp_path, machine, logger)
    assert removals.remove_apt(ctx, ["vim"]) == []
    assert not machine.ran("sudo", "apt-get", "remove")
    assert any("simulation failed" in warning for warning in logger.warnings)


def test_simulation_failure_warning_names_the_exit_code_and_stderr(tmp_path):
    machine = Machine(simulation_code=100, simulation_stderr="E: Unable to locate package vim\n")
    logger = Capture()
    removals.remove_apt(system_context(tmp_path, machine, logger), ["vim"])
    assert logger.warnings == ["Skipping vim: apt simulation failed (exit 100: E: Unable to locate package vim)."]


def test_remove_apt_skips_when_simulation_lists_nothing(tmp_path):
    machine = Machine(simulations={"vim": ""})
    logger = Capture()
    ctx = system_context(tmp_path, machine, logger)
    assert removals.remove_apt(ctx, ["vim"]) == []
    assert not machine.ran("sudo", "apt-get", "remove")
    assert logger.warnings == ["Skipping vim: apt simulation failed (it does not list vim)."]


def test_remove_apt_tracks_undo(tmp_path):
    machine = Machine(simulations={"vim": "Remv vim [1]\n"})
    ctx = system_context(tmp_path, machine)
    removals.remove_apt(ctx, ["vim"])
    assert ctx.changes.entries() == ["APT_REMOVED:vim"]


def test_failed_apt_removal_is_not_returned_and_does_not_stop_others(tmp_path):
    machine = Machine(
        simulations={"a": "Remv a\n", "b": "Remv b\n"},
        failing=[("sudo", "apt-get", "remove", "-y", "a")],
    )
    ctx = system_context(tmp_path, machine)
    assert removals.remove_apt(ctx, ["a", "b"]) == ["b"]
    assert ctx.changes.entries() == ["APT_REMOVED:b"]


def test_remove_flatpaks_tracks_undo(tmp_path):
    machine = Machine(failing=[("flatpak", "uninstall", "--user", "-y", "--noninteractive", "com.bad.Bad")])
    changes = RollbackLog(tmp_path / "rollback.log")
    removed = removals.remove_flatpaks(tooling(tmp_path, machine), changes, ["com.bad.Bad", "com.slack.Slack"])
    assert removed == ["com.slack.Slack"]
    assert machine.ran("flatpak", "uninstall", "--user", "-y", "--noninteractive", "com.slack.Slack")
    assert changes.entries() == ["FLATPAK_REMOVED:com.slack.Slack"]
