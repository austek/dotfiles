import http.client
from types import SimpleNamespace

import pytest
from dotfiles_setup import post_apt_installers, tool_upgrades
from dotfiles_setup.log import Logger
from dotfiles_setup.tooling import Tooling, run_command


@pytest.fixture(autouse=True)
def nothing_on_path(monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name, path=None: None)


class Machine:
    def __init__(self, outputs=None, fail=()):
        self.commands = []
        self.outputs = outputs or {}
        self.fail = tuple(fail)

    def __call__(self, argv, **kwargs):
        self.commands.append(list(argv))
        if argv[:2] == ["dpkg", "--compare-versions"]:
            return run_command(argv, **kwargs)
        failed = any(argv[: len(p)] == list(p) for p in self.fail)
        stdout = next((out for p, out in self.outputs.items() if argv[: len(p)] == list(p)), "")
        return SimpleNamespace(returncode=1 if failed else 0, stdout=stdout, stderr="")

    def ran(self, *prefix):
        return any(c[: len(prefix)] == list(prefix) for c in self.commands)


def make(tmp_path, machine, dry_run=False):
    downloads = []

    def download(url, dest):
        downloads.append(url)
        dest.write_text("#!/bin/sh\n")

    t = Tooling(Logger(dry_run=dry_run, verbosity=1), tmp_path, run=machine, download=download)
    return t, downloads


def executable(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("")
    path.chmod(0o755)
    return path


def local_bin(tmp_path, name):
    return executable(tmp_path / ".local/bin" / name)


def on_path(monkeypatch, **paths):
    monkeypatch.setattr("shutil.which", lambda name, path=None: paths.get(name))


def test_nothing_installed_means_nothing_runs(tmp_path):
    machine = Machine()
    t, downloads = make(tmp_path, machine)
    tool_upgrades.upgrade_tools(t, {"coderabbit", "ruff", "auditr", "cargo-audit", "sdkman"})
    assert machine.commands == []
    assert downloads == []


def coderabbit_on_path(tmp_path, monkeypatch):
    path = str(local_bin(tmp_path, "coderabbit"))
    on_path(monkeypatch, coderabbit=path)
    return path


def test_coderabbit_updates_itself(tmp_path, monkeypatch):
    path = coderabbit_on_path(tmp_path, monkeypatch)
    machine = Machine()
    t, _ = make(tmp_path, machine)
    tool_upgrades.upgrade_tools(t, {"coderabbit"})
    assert machine.ran(path, "update")


def test_a_coderabbit_installed_elsewhere_is_left_alone(tmp_path, monkeypatch):
    on_path(monkeypatch, coderabbit="/x/coderabbit")
    machine = Machine()
    t, _ = make(tmp_path, machine)
    tool_upgrades.upgrade_tools(t, {"coderabbit"})
    assert machine.commands == []


def test_an_auditr_not_installed_by_pipx_is_left_alone(tmp_path, monkeypatch):
    binary = str(local_bin(tmp_path, "auditr"))
    on_path(monkeypatch, auditr=binary, pipx="/usr/bin/pipx")
    machine = Machine(outputs={(binary, "version"): "auditr 0.0.1\n"})
    t, _ = make(tmp_path, machine)
    tool_upgrades.upgrade_tools(t, {"auditr"})
    assert not machine.ran("pipx")


def linked(tmp_path, tool):
    """A pipx install as it looks on PATH: a link in `~/.local/bin` into the venv."""
    real = executable(tmp_path / f".local/share/pipx/venvs/{tool}/bin/{tool}")
    link = tmp_path / ".local/bin" / tool
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(real)
    return str(link)


def test_a_linked_pipx_ruff_is_upgraded(tmp_path, monkeypatch):
    on_path(monkeypatch, ruff=linked(tmp_path, "ruff"), pipx="/usr/bin/pipx")
    machine = Machine()
    t, _ = make(tmp_path, machine)
    tool_upgrades.upgrade_tools(t, {"ruff"})
    assert machine.ran("pipx", "upgrade", "--quiet", "ruff")


def test_a_linked_pipx_auditr_is_upgraded(tmp_path, monkeypatch):
    binary = linked(tmp_path, "auditr")
    on_path(monkeypatch, auditr=binary, pipx="/usr/bin/pipx")
    machine = Machine(outputs={(binary, "version"): "auditr 0.0.1\n"})
    t, _ = make(tmp_path, machine)
    tool_upgrades.upgrade_tools(t, {"auditr"})
    assert machine.ran("pipx", "install")


def test_a_global_pipx_ruff_is_left_alone(tmp_path, monkeypatch, capsys):
    home = tmp_path / "home"
    home.mkdir()
    binary = str(executable(tmp_path / "opt/pipx/venvs/ruff/bin/ruff"))
    on_path(monkeypatch, ruff=binary, pipx="/usr/bin/pipx")
    machine = Machine()
    t, _ = make(home, machine)
    tool_upgrades.upgrade_tools(t, {"ruff"})
    assert machine.commands == []
    assert "Leaving it" in capsys.readouterr().out


def test_an_auditr_with_an_unreadable_version_is_reported(tmp_path, monkeypatch, capsys):
    assert not auditr(tmp_path, monkeypatch, "unknown").ran("pipx")
    assert "Could not read the installed auditr version" in capsys.readouterr().out


def test_an_auditr_version_dpkg_cannot_compare_is_reported(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(tool_upgrades, "_is_older", lambda t, installed, pinned: None)
    assert not auditr(tmp_path, monkeypatch, "0.0.1").ran("pipx")
    assert "Could not compare auditr v0.0.1" in capsys.readouterr().out


def rustup(tmp_path):
    return str(executable(tmp_path / ".cargo/bin/rustup"))


def test_rust_is_updated_before_cargo_audit_is_built(tmp_path, monkeypatch):
    path = rustup(tmp_path)
    local_bin(tmp_path, "cargo-audit")
    on_path(monkeypatch, cargo="/usr/bin/cargo")
    machine = Machine(outputs={("cargo", "--version"): "cargo 1.93.0\n"})
    t, _ = make(tmp_path, machine)
    tool_upgrades.upgrade_tools(t, {"cargo-audit"})
    ran = [command[:2] for command in machine.commands]
    assert ran.index([path, "update"]) < ran.index(["/usr/bin/cargo", "install"])


def test_the_stable_rust_toolchain_is_updated(tmp_path):
    path = rustup(tmp_path)
    machine = Machine()
    t, _ = make(tmp_path, machine)
    tool_upgrades.upgrade_tools(t, set())
    assert machine.ran(path, "update", "stable")


def test_a_missing_stable_toolchain_is_not_installed_by_an_upgrade(tmp_path):
    path = rustup(tmp_path)
    machine = Machine(fail=[(path, "component")])
    t, _ = make(tmp_path, machine)
    tool_upgrades.upgrade_tools(t, set())
    assert not machine.ran(path, "update")


def test_a_failed_cargo_audit_update_gives_the_command(tmp_path, monkeypatch, capsys):
    local_bin(tmp_path, "cargo-audit")
    on_path(monkeypatch, cargo="/usr/bin/cargo")
    machine = Machine(outputs={("cargo", "--version"): "cargo 1.93.0\n"}, fail=[("/usr/bin/cargo", "install")])
    t, _ = make(tmp_path, machine)
    tool_upgrades.upgrade_tools(t, {"cargo-audit"})
    assert "Run it manually: cargo install" in capsys.readouterr().err


def test_a_failed_rtk_update_gives_the_address(tmp_path, monkeypatch, capsys):
    on_path(monkeypatch, rtk=str(local_bin(tmp_path, "rtk")))
    t, _ = make(tmp_path, Machine(fail=[("sh",)]))
    tool_upgrades.upgrade_tools(t, set())
    assert tool_upgrades.claude_tools.RTK_INSTALL_URL in capsys.readouterr().err


def caveman_shim(tmp_path, monkeypatch, holds_package=True):
    """Shims in `/x` for a Node whose global npm folder is the returned path."""
    on_path(monkeypatch, caveman="/x/caveman", npm="/x/npm")
    root = tmp_path / "node/lib/node_modules"
    (root / "@caveman-ai/cli" if holds_package else root).mkdir(parents=True)
    return root


def test_a_failed_caveman_install_does_not_set_up_the_engine(tmp_path, monkeypatch):
    root = caveman_shim(tmp_path, monkeypatch)
    machine = Machine(outputs={("npm", "root", "-g"): f"{root}\n"}, fail=[("npm", "install")])
    t, _ = make(tmp_path, machine)
    tool_upgrades.upgrade_tools(t, set())
    assert machine.ran("npm", "install")
    assert not machine.ran("/x/caveman", "setup")


def test_a_dry_run_leaves_every_other_tool_alone(tmp_path, monkeypatch, capsys):
    local_bin(tmp_path, "cargo-audit")
    auditr_link = linked(tmp_path, "auditr")
    on_path(
        monkeypatch, auditr=auditr_link, ruff=linked(tmp_path, "ruff"), pipx="/usr/bin/pipx",
        rtk=str(local_bin(tmp_path, "rtk")),
    )
    machine = Machine(outputs={(auditr_link, "version"): "auditr 0.0.1\n"})
    t, downloads = make(tmp_path, machine, dry_run=True)
    tool_upgrades.upgrade_tools(t, {"ruff", "auditr", "cargo-audit"})
    assert downloads == []
    assert [c for c in machine.commands if c[0] not in (auditr_link, "dpkg")] == []
    out = capsys.readouterr().out
    assert all(f"Would {what}" in out for what in ("update ruff", "upgrade auditr", "update cargo-audit", "update the rtk"))


def test_the_sdkman_script_runs_selfupdate_under_bash(tmp_path):
    marker = tmp_path / "ran"
    init = tmp_path / ".sdkman/bin/sdkman-init.sh"
    init.parent.mkdir(parents=True)
    init.write_text(f'sdk() {{ echo "$@" >> "{marker}"; }}\n')
    t, _ = make(tmp_path, run_command)
    tool_upgrades.upgrade_tools(t, {"sdkman"})
    assert "selfupdate" in marker.read_text()


def test_a_caveman_outside_the_active_npm_is_left_alone(tmp_path, monkeypatch):
    on_path(monkeypatch, caveman="/old/caveman", npm="/x/npm")
    machine = Machine()
    t, _ = make(tmp_path, machine)
    tool_upgrades.upgrade_tools(t, set())
    assert machine.commands == []


def test_an_updater_that_cannot_start_does_not_abort_the_rest(tmp_path, monkeypatch, capsys):
    coderabbit_on_path(tmp_path, monkeypatch)
    executable(tmp_path / ".sdkman/bin/sdkman-init.sh")
    ran = []

    def run(argv, **kwargs):
        ran.append(argv[0])
        if argv[0].endswith("coderabbit"):
            raise OSError("Exec format error")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    t, _ = make(tmp_path, run)
    tool_upgrades.upgrade_tools(t, {"coderabbit", "sdkman"})
    assert "bash" in ran
    assert "Exec format error" in capsys.readouterr().err


@pytest.mark.parametrize(
    "error", [UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad byte"), http.client.IncompleteRead(b"")],
)
def test_a_garbled_updater_does_not_abort_the_rest(tmp_path, monkeypatch, capsys, error):
    path = coderabbit_on_path(tmp_path, monkeypatch)
    executable(tmp_path / ".sdkman/bin/sdkman-init.sh")
    ran = []

    def run(argv, **kwargs):
        ran.append(argv[0])
        if argv[0] == path:
            raise error
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    t, _ = make(tmp_path, run)
    tool_upgrades.upgrade_tools(t, {"coderabbit", "sdkman"})
    assert "bash" in ran
    assert "Could not update coderabbit" in capsys.readouterr().err


def test_a_global_pipx_auditr_is_left_alone(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    binary = str(executable(tmp_path / "opt/pipx/venvs/auditr/bin/auditr"))
    on_path(monkeypatch, auditr=binary, pipx="/usr/bin/pipx")
    machine = Machine(outputs={(binary, "version"): "auditr 0.0.1\n"})
    t, _ = make(home, machine)
    tool_upgrades.upgrade_tools(t, {"auditr"})
    assert not machine.ran("pipx")


def test_a_caveman_under_an_older_node_is_updated_with_that_npm(tmp_path, monkeypatch):
    older = tmp_path / ".nvm/versions/node/v20.0.0/bin"
    caveman = str(executable(older / "caveman"))
    executable(older / "npm")
    (older.parent / "lib/node_modules/@caveman-ai/cli").mkdir(parents=True)
    monkeypatch.setattr("shutil.which", lambda name, path=None: str(older / name) if path == str(older) else None)
    seen = []

    def run(argv, **kwargs):
        seen.append((argv[0], kwargs["env"]["PATH"].split(":")[0]))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    t, _ = make(tmp_path, run)
    tool_upgrades.upgrade_tools(t, set())
    assert seen == [("npm", str(older)), (caveman, str(older))]


def test_a_caveman_update_stays_in_the_prefix_that_holds_it(tmp_path, monkeypatch):
    prefix = tmp_path / ".nvm/versions/node/v20.0.0"
    (prefix / "lib/node_modules/@caveman-ai/cli").mkdir(parents=True)
    on_path(monkeypatch, caveman=str(prefix / "bin/caveman"), npm=str(prefix / "bin/npm"))
    machine = Machine()
    t, _ = make(tmp_path, machine)
    tool_upgrades.upgrade_tools(t, set())
    assert machine.ran(*tool_upgrades.CAVEMAN_UPDATE, "--prefix", str(prefix))


def test_an_unwanted_tool_is_not_updated(tmp_path, monkeypatch):
    on_path(monkeypatch, coderabbit="/x/coderabbit")
    machine = Machine()
    t, _ = make(tmp_path, machine)
    tool_upgrades.upgrade_tools(t, set())
    assert machine.commands == []


def test_a_failed_update_is_logged_and_the_rest_still_run(tmp_path, monkeypatch, capsys):
    path = coderabbit_on_path(tmp_path, monkeypatch)
    executable(tmp_path / ".sdkman/bin/sdkman-init.sh")
    machine = Machine(fail=[(path,)])
    t, _ = make(tmp_path, machine)
    tool_upgrades.upgrade_tools(t, {"coderabbit", "sdkman"})
    assert "Failed to update CodeRabbit CLI" in capsys.readouterr().err
    assert machine.ran("bash", "-c", tool_upgrades.SDKMAN_UPDATE)


def test_ruff_is_upgraded_when_pipx_manages_it(tmp_path, monkeypatch):
    real = executable(tmp_path / ".local/share/pipx/venvs/ruff/bin/ruff")
    on_path(monkeypatch, ruff=str(real), pipx="/usr/bin/pipx")
    machine = Machine()
    t, _ = make(tmp_path, machine)
    tool_upgrades.upgrade_tools(t, {"ruff"})
    assert machine.ran("pipx", "upgrade", "--quiet", "ruff")


def test_ruff_from_another_installer_is_left_alone(tmp_path, monkeypatch, capsys):
    on_path(monkeypatch, ruff="/usr/bin/ruff", pipx="/usr/bin/pipx")
    machine = Machine()
    t, _ = make(tmp_path, machine)
    tool_upgrades.upgrade_tools(t, {"ruff"})
    assert machine.commands == []
    assert "not installed by pipx or uv" in capsys.readouterr().out


def test_ruff_is_upgraded_when_uv_manages_it(tmp_path, monkeypatch):
    real = executable(tmp_path / ".local/share/uv/tools/ruff/bin/ruff")
    on_path(monkeypatch, ruff=str(real), uv="/x/uv")
    machine = Machine()
    t, _ = make(tmp_path, machine)
    tool_upgrades.upgrade_tools(t, {"ruff"})
    assert machine.ran("uv", "tool", "upgrade", "ruff")


def auditr(tmp_path, monkeypatch, version):
    binary = str(executable(tmp_path / ".local/share/pipx/venvs/auditr/bin/auditr"))
    on_path(monkeypatch, auditr=binary, pipx="/usr/bin/pipx")
    machine = Machine(outputs={(binary, "version"): f"auditr {version}\n"})
    t, _ = make(tmp_path, machine)
    tool_upgrades.upgrade_tools(t, {"auditr"})
    return machine


def test_auditr_moves_to_the_pin_when_older(tmp_path, monkeypatch):
    machine = auditr(tmp_path, monkeypatch, "0.9.0")
    pin = f"auditr=={post_apt_installers.AUDITR_VERSION}"
    assert machine.ran("pipx", "install", "--quiet", "--force", "--python", "python3", pin)
    assert machine.ran("pipx", "inject", "--quiet", "auditr", "packaging")


def test_auditr_at_the_pin_is_kept(tmp_path, monkeypatch):
    assert not auditr(tmp_path, monkeypatch, post_apt_installers.AUDITR_VERSION).ran("pipx")


def test_cargo_audit_reinstalls_the_latest_crate(tmp_path, monkeypatch):
    local_bin(tmp_path, "cargo-audit")
    on_path(monkeypatch, cargo="/usr/bin/cargo")
    machine = Machine(outputs={("cargo", "--version"): "cargo 1.93.0\n"})
    t, _ = make(tmp_path, machine)
    tool_upgrades.upgrade_tools(t, {"cargo-audit"})
    root = str(tmp_path / ".local")
    assert machine.ran("/usr/bin/cargo", "install", "--locked", "--quiet", "--root", root, "cargo-audit")


def test_rtk_in_local_bin_reruns_its_installer(tmp_path, monkeypatch):
    path = local_bin(tmp_path, "rtk")
    on_path(monkeypatch, rtk=str(path))
    machine = Machine()
    t, downloads = make(tmp_path, machine)
    tool_upgrades.upgrade_tools(t, set())
    assert downloads == [tool_upgrades.claude_tools.RTK_INSTALL_URL]


def test_rtk_from_a_system_package_is_left_alone(tmp_path, monkeypatch, capsys):
    on_path(monkeypatch, rtk="/usr/bin/rtk")
    t, downloads = make(tmp_path, Machine())
    tool_upgrades.upgrade_tools(t, set())
    assert downloads == []
    assert "rtk is installed outside ~/.local/bin" in capsys.readouterr().out


@pytest.mark.parametrize("failed", [(), [("npm", "root")]], ids=["another-prefix", "npm-root-fails"])
def test_a_caveman_npm_would_not_update_is_left_alone(tmp_path, monkeypatch, capsys, failed):
    root = caveman_shim(tmp_path, monkeypatch, holds_package=False)
    machine = Machine(outputs={("npm", "root", "-g"): f"{root}\n"}, fail=failed)
    t, _ = make(tmp_path, machine)
    tool_upgrades.upgrade_tools(t, set())
    assert machine.commands == [["npm", "root", "-g"]]
    assert "Could not confirm" in capsys.readouterr().out


def test_a_caveman_shim_updates_through_npm(tmp_path, monkeypatch):
    root = caveman_shim(tmp_path, monkeypatch)
    machine = Machine(outputs={("npm", "root", "-g"): f"{root}\n"})
    t, _ = make(tmp_path, machine)
    tool_upgrades.upgrade_tools(t, set())
    assert machine.ran("npm", "install", "-g", "--ignore-scripts", "@caveman-ai/cli@latest")


def linked_caveman(tmp_path, monkeypatch, modules):
    """A `caveman` beside npm that links to the package in the `modules` folder."""
    (tmp_path / "bin").mkdir()
    link = tmp_path / "bin/caveman"
    link.symlink_to(executable(modules / "@caveman-ai/cli/dist/index.js"))
    on_path(monkeypatch, caveman=str(link), npm=str(tmp_path / "bin/npm"))


@pytest.mark.parametrize("npm_root", ["node/lib/node_modules", "lib/node_modules"], ids=["npm-root", "own-prefix"])
def test_a_caveman_linked_to_another_copy_is_left_alone(tmp_path, monkeypatch, capsys, npm_root):
    linked_caveman(tmp_path, monkeypatch, tmp_path / "old/lib/node_modules")
    (tmp_path / npm_root / "@caveman-ai/cli").mkdir(parents=True)
    machine = Machine(outputs={("npm", "root", "-g"): f"{tmp_path / npm_root}\n"})
    t, _ = make(tmp_path, machine)
    tool_upgrades.upgrade_tools(t, set())
    assert machine.commands == [["npm", "root", "-g"]]
    assert "Could not confirm" in capsys.readouterr().out


def test_a_caveman_linked_into_the_npm_root_is_updated(tmp_path, monkeypatch):
    root = tmp_path / "node/lib/node_modules"
    linked_caveman(tmp_path, monkeypatch, root)
    machine = Machine(outputs={("npm", "root", "-g"): f"{root}\n"})
    t, _ = make(tmp_path, machine)
    tool_upgrades.upgrade_tools(t, set())
    assert machine.commands[1] == tool_upgrades.CAVEMAN_UPDATE


def test_a_dry_run_changes_nothing(tmp_path, monkeypatch, capsys):
    on_path(monkeypatch, coderabbit=str(local_bin(tmp_path, "coderabbit")), caveman="/x/caveman", npm="/x/npm")
    executable(tmp_path / ".sdkman/bin/sdkman-init.sh")
    machine = Machine()
    t, _ = make(tmp_path, machine, dry_run=True)
    tool_upgrades.upgrade_tools(t, {"coderabbit", "sdkman"})
    assert machine.commands == []
    assert "Would update CodeRabbit CLI" in capsys.readouterr().out
