from pathlib import Path
from types import SimpleNamespace

import pytest
from dotfiles_setup import system_steps as ss
from dotfiles_setup import tools
from dotfiles_setup.log import Logger
from dotfiles_setup.rollback import RollbackLog


class Machine:
    def __init__(self, failing=(), outputs=None):
        self.commands = []
        self.failing = tuple(failing)
        self.outputs = outputs or {}

    def __call__(self, argv, **kwargs):
        self.commands.append(list(argv))
        failed = any(argv[: len(p)] == list(p) for p in self.failing)
        out = next((v for p, v in self.outputs.items() if argv[: len(p)] == list(p)), "")
        return SimpleNamespace(returncode=1 if failed else 0, stdout=out, stderr="")

    def ran(self, *prefix):
        return any(c[: len(prefix)] == list(prefix) for c in self.commands)


@pytest.fixture
def on_path(monkeypatch):
    present = set()
    monkeypatch.setattr("shutil.which", lambda name, path=None: f"/usr/bin/{name}" if name in present else None)
    return present


def make(tmp_path, machine, packages=(), dry_run=False):
    t = tools.Tooling(Logger(dry_run=dry_run, verbosity=1), tmp_path, run=machine)
    return ss.SystemContext(t, tmp_path / "repo", frozenset(packages), RollbackLog(tmp_path / "rollback.log"))


def test_core_dependencies_are_installed_with_apt(tmp_path):
    machine = Machine()
    assert ss.install_core_deps(make(tmp_path, machine))
    assert machine.commands == [["sudo", "apt-get", "install", "-y", *ss.CORE_PACKAGES]]


def test_sdkman_needs_unzip_and_zip_before_the_package_step(tmp_path):
    assert {"unzip", "zip"} <= set(ss.CORE_PACKAGES)


def test_the_coderabbit_installer_needs_openssl_before_the_package_step():
    assert "openssl" in ss.CORE_PACKAGES


def test_the_ppa_steps_get_add_apt_repository_from_the_core_packages(tmp_path):
    assert "software-properties-common" in ss.CORE_PACKAGES


def test_a_failed_core_install_stops_the_run(tmp_path):
    assert not ss.install_core_deps(make(tmp_path, Machine(failing=[("sudo",)])))


def test_core_dependencies_are_not_installed_in_a_dry_run(tmp_path):
    machine = Machine()
    assert ss.install_core_deps(make(tmp_path, machine, dry_run=True))
    assert machine.commands == []


def test_snapd_is_blocked_with_a_root_stow_and_the_stow_is_tracked(tmp_path, on_path):
    machine = Machine()
    ctx = make(tmp_path, machine)
    assert ss.disable_snapd(ctx)
    assert machine.commands == [
        ["sudo", "stow", f"--dir={tmp_path / 'repo'}", "--restow", "--target=/", "--verbose=1", "--ignore=sysctl\\.d", "system"],
    ]
    assert ctx.changes.entries() == ["STOW_ROOT:system"]


def test_a_failed_system_stow_is_not_tracked_but_does_not_stop_the_step(tmp_path, on_path):
    ctx = make(tmp_path, Machine(failing=[("sudo", "stow")]))
    assert ss.disable_snapd(ctx)
    assert ctx.changes.entries() == []


def test_snap_packages_and_snapd_are_removed(tmp_path, on_path):
    on_path.add("snap")
    listing = "Name Version Rev\nfirefox 1 2\ncore22 1 2\n"
    machine = Machine(outputs={("snap", "list"): listing})
    assert ss.disable_snapd(make(tmp_path, machine))
    assert machine.ran("sudo", "snap", "remove", "--purge", "firefox")
    assert machine.ran("sudo", "snap", "remove", "--purge", "core22")
    assert machine.ran("sudo", "apt-get", "remove", "-y", "--purge", "snapd")
    assert machine.ran("sudo", "apt-get", "-y", "autoremove", "--purge")


def test_a_snap_that_will_not_remove_does_not_stop_the_rest(tmp_path, on_path):
    on_path.add("snap")
    machine = Machine(failing=[("sudo", "snap", "remove")], outputs={("snap", "list"): "h\nfirefox 1 2\nlxd 1 2\n"})
    assert ss.disable_snapd(make(tmp_path, machine))
    assert machine.ran("sudo", "snap", "remove", "--purge", "lxd")
    assert machine.ran("sudo", "apt-get", "remove")


def test_a_failed_autoremove_stops_the_run(tmp_path, on_path):
    on_path.add("snap")
    machine = Machine(failing=[("sudo", "apt-get", "-y", "autoremove")])
    assert not ss.disable_snapd(make(tmp_path, machine))


def test_snapd_removal_is_a_dry_run_notice_only(tmp_path, on_path):
    machine = Machine()
    assert ss.disable_snapd(make(tmp_path, machine, dry_run=True))
    assert machine.commands == []


def test_snap_is_stripped_from_the_system_path_after_a_tracked_backup(tmp_path):
    env = tmp_path / "environment"
    env.write_text('PATH="/usr/bin:/snap/bin"\n')
    machine = Machine()
    ctx = make(tmp_path, machine)
    assert ss.strip_snap_from_system_path(ctx, env)
    assert machine.commands[0][:4] == ["sudo", "cp", "-a", str(env)]
    assert machine.commands[1] == ["sudo", "sed", "-i", "-e", "s#:/snap/bin##g", "-e", "s#/snap/bin:##g", str(env)]
    assert ctx.changes.entries()[0].startswith(f"FILE_BACKUP:{env}.backup-")


def test_a_path_without_snap_is_left_alone(tmp_path):
    env = tmp_path / "environment"
    env.write_text('PATH="/usr/bin"\n')
    machine = Machine()
    assert ss.strip_snap_from_system_path(make(tmp_path, machine), env)
    assert machine.commands == []


def test_a_missing_environment_file_is_skipped(tmp_path):
    machine = Machine()
    assert ss.strip_snap_from_system_path(make(tmp_path, machine), tmp_path / "missing")
    assert machine.commands == []


def test_the_path_edit_is_a_dry_run_notice_only(tmp_path):
    env = tmp_path / "environment"
    env.write_text("/snap/bin")
    machine = Machine()
    assert ss.strip_snap_from_system_path(make(tmp_path, machine, dry_run=True), env)
    assert machine.commands == []


def test_gpaste_is_skipped_unless_selected(tmp_path, on_path):
    on_path.add("gnome-extensions")
    machine = Machine()
    assert ss.enable_gpaste_extension(make(tmp_path, machine)) is None
    assert machine.commands == []


def test_gpaste_is_enabled_when_selected(tmp_path, on_path):
    on_path.add("gnome-extensions")
    machine = Machine()
    ss.enable_gpaste_extension(make(tmp_path, machine, packages=["gnome-shell-extension-gpaste"]))
    assert machine.ran("gnome-extensions", "enable", ss.GPASTE_ID)


def test_gpaste_without_gnome_extensions_is_skipped(tmp_path, on_path):
    machine = Machine()
    ss.enable_gpaste_extension(make(tmp_path, machine, packages=["gnome-shell-extension-gpaste"]))
    assert machine.commands == []


def test_a_failed_gpaste_enable_only_warns(tmp_path, on_path):
    on_path.add("gnome-extensions")
    machine = Machine(failing=[("gnome-extensions",)])
    assert ss.enable_gpaste_extension(make(tmp_path, machine, packages=["gnome-shell-extension-gpaste"])) is None


def test_the_docker_group_is_ignored_without_docker(tmp_path):
    machine = Machine()
    assert ss.configure_docker_group(make(tmp_path, machine), "ali")
    assert machine.commands == []


def test_the_docker_group_is_created_and_the_user_added_and_tracked(tmp_path):
    machine = Machine(failing=[("getent",)], outputs={("groups",): "ali : ali sudo"})
    ctx = make(tmp_path, machine, packages=["docker-ce"])
    assert ss.configure_docker_group(ctx, "ali")
    assert machine.ran("sudo", "groupadd", "docker")
    assert machine.ran("sudo", "usermod", "-aG", "docker", "ali")
    assert ctx.changes.entries() == ["DOCKER_GROUP:ali"]


def test_a_user_already_in_the_docker_group_is_left_alone(tmp_path):
    machine = Machine(outputs={("groups",): "ali : ali docker"})
    ctx = make(tmp_path, machine, packages=["docker-ce"])
    assert ss.configure_docker_group(ctx, "ali")
    assert not machine.ran("sudo")
    assert ctx.changes.entries() == []


def test_a_group_named_like_docker_is_not_mistaken_for_it(tmp_path):
    machine = Machine(outputs={("groups",): "ali : ali docker-rootless"})
    assert ss.configure_docker_group(make(tmp_path, machine, packages=["docker-ce"]), "ali")
    assert machine.ran("sudo", "usermod", "-aG", "docker", "ali")


def test_the_docker_group_is_a_dry_run_notice_only(tmp_path):
    machine = Machine(failing=[("getent",)], outputs={("groups",): "ali : ali"})
    assert ss.configure_docker_group(make(tmp_path, machine, packages=["docker-ce"], dry_run=True), "ali")
    assert not machine.ran("sudo")


def test_passwordless_sudo_needs_no_prompt(tmp_path):
    machine = Machine()
    session = ss.SudoSession(make(tmp_path, machine))
    assert session.start()
    session.stop()
    assert machine.commands == [["sudo", "-n", "true"]]


def test_a_sudo_that_needs_a_password_is_prompted_with_validate(tmp_path):
    machine = Machine(failing=[("sudo", "-n")])
    session = ss.SudoSession(make(tmp_path, machine))
    assert session.start()
    session.stop()
    assert machine.commands == [["sudo", "-n", "true"], ["sudo", "-v"]]


def test_a_failed_sudo_prompt_fails_the_session(tmp_path):
    machine = Machine(failing=[("sudo", "-n"), ("sudo", "-v")])
    assert not ss.SudoSession(make(tmp_path, machine)).start()


def test_sudo_is_not_prompted_in_a_dry_run(tmp_path):
    machine = Machine()
    assert ss.SudoSession(make(tmp_path, machine, dry_run=True)).start()
    assert machine.commands == []


def test_the_refresh_loop_renews_credentials_until_stopped(tmp_path, monkeypatch):
    monkeypatch.setattr(ss, "SUDO_REFRESH_SECONDS", 0.01)
    machine = Machine()
    session = ss.SudoSession(make(tmp_path, machine))
    session.start()
    for _ in range(200):
        if machine.ran("sudo", "-n", "true"):
            break
        session._thread.join(0.01)
    session.stop()
    session._thread.join(1)
    assert machine.ran("sudo", "-n", "true")
    assert not session._thread.is_alive()


def _sysctl_repo(tmp_path, content="fs.inotify.max_user_instances = 1024\n"):
    source = tmp_path / "repo" / "system/etc/sysctl.d" / "99-inotify.conf"
    source.parent.mkdir(parents=True)
    source.write_text(content)
    return source, tmp_path / "etc" / "sysctl.d"


def test_sysctl_settings_are_installed_as_regular_files_and_reloaded(tmp_path):
    source, target = _sysctl_repo(tmp_path)
    machine = Machine()
    ctx = make(tmp_path, machine)
    assert ss.install_sysctl(ctx, target)
    assert machine.commands == [
        ["sudo", "install", "-m", "0644", str(source), str(target / "99-inotify.conf")],
        ["sudo", "sysctl", "-p", str(target / "99-inotify.conf")],
    ]
    assert ctx.changes.entries() == [f"FILE_CREATED:{target / '99-inotify.conf'}"]


def test_an_existing_sysctl_file_is_moved_aside_and_recorded_before_the_new_one(tmp_path, monkeypatch):
    source, target = _sysctl_repo(tmp_path)
    target.mkdir(parents=True)
    destination = target / "99-inotify.conf"
    destination.symlink_to(source)
    monkeypatch.setattr("time.time", lambda: 1234.0)
    machine = Machine()
    ctx = make(tmp_path, machine)
    assert ss.install_sysctl(ctx, target)
    backup = f"{destination}.backup-1234"
    assert machine.commands[0] == ["sudo", "mv", str(destination), backup]
    assert ctx.changes.entries() == [f"FILE_BACKUP:{backup}|{destination}", f"FILE_CREATED:{destination}"]


def test_a_failed_sysctl_reload_fails_the_step_and_names_the_command_to_rerun(tmp_path, capsys):
    _, target = _sysctl_repo(tmp_path)
    ctx = make(tmp_path, Machine(failing=[("sudo", "sysctl")]))
    assert not ss.install_sysctl(ctx, target)
    assert f"sudo sysctl -p {target / '99-inotify.conf'}" in capsys.readouterr().out


def test_a_failed_sysctl_move_aside_installs_nothing(tmp_path):
    source, target = _sysctl_repo(tmp_path)
    target.mkdir(parents=True)
    (target / "99-inotify.conf").symlink_to(source)
    machine = Machine(failing=[("sudo", "mv")])
    ctx = make(tmp_path, machine)
    assert not ss.install_sysctl(ctx, target)
    assert not machine.ran("sudo", "install")
    assert ctx.changes.entries() == []


def test_a_sysctl_symlink_into_the_checkout_is_replaced(tmp_path):
    source, target = _sysctl_repo(tmp_path)
    target.mkdir(parents=True)
    (target / "99-inotify.conf").symlink_to(source)
    assert ss.sysctl_pending(make(tmp_path, Machine()), target) == ["99-inotify.conf"]


_KERNEL_APPLIED = {("sysctl", "-n", "fs.inotify.max_user_instances"): "1024\n"}


def test_an_identical_applied_regular_sysctl_file_is_left_alone(tmp_path):
    source, target = _sysctl_repo(tmp_path)
    target.mkdir(parents=True)
    (target / "99-inotify.conf").write_text(source.read_text())
    machine = Machine(outputs=_KERNEL_APPLIED)
    assert ss.install_sysctl(make(tmp_path, machine), target)
    assert not machine.ran("sudo")


def test_an_installed_sysctl_file_the_kernel_does_not_hold_is_applied_without_a_new_copy(tmp_path):
    source, target = _sysctl_repo(tmp_path)
    target.mkdir(parents=True)
    destination = target / "99-inotify.conf"
    destination.write_text(source.read_text())
    machine = Machine(outputs={("sysctl", "-n", "fs.inotify.max_user_instances"): "128\n"})
    ctx = make(tmp_path, machine)
    assert ss.sysctl_pending(ctx, target) == ["99-inotify.conf"]
    assert ss.install_sysctl(ctx, target)
    assert [c for c in machine.commands if c[0] == "sudo"] == [["sudo", "sysctl", "-p", str(destination)]]
    assert ctx.changes.entries() == []


def test_a_sysctl_file_stays_pending_after_its_reload_failed(tmp_path):
    source, target = _sysctl_repo(tmp_path)
    target.mkdir(parents=True)
    (target / "99-inotify.conf").write_text(source.read_text())
    machine = Machine(failing=[("sudo", "sysctl")], outputs={("sysctl", "-n", "fs.inotify.max_user_instances"): "128\n"})
    ctx = make(tmp_path, machine)
    assert not ss.install_sysctl(ctx, target)
    assert ss.sysctl_pending(ctx, target) == ["99-inotify.conf"]


def test_an_unreadable_installed_sysctl_file_is_pending_instead_of_aborting_the_plan(tmp_path, monkeypatch):
    source, target = _sysctl_repo(tmp_path)
    target.mkdir(parents=True)
    destination = target / "99-inotify.conf"
    destination.write_text(source.read_text())
    real_read_bytes = Path.read_bytes

    def read_bytes(path):
        if path == destination:
            raise PermissionError(path)
        return real_read_bytes(path)

    monkeypatch.setattr(Path, "read_bytes", read_bytes)
    assert ss.sysctl_pending(make(tmp_path, Machine(outputs=_KERNEL_APPLIED)), target) == ["99-inotify.conf"]


def test_a_changed_sysctl_file_is_installed_again(tmp_path):
    _, target = _sysctl_repo(tmp_path)
    target.mkdir(parents=True)
    (target / "99-inotify.conf").write_text("fs.inotify.max_user_instances = 128\n")
    assert ss.sysctl_pending(make(tmp_path, Machine()), target) == ["99-inotify.conf"]


def test_sysctl_settings_are_not_installed_in_a_dry_run(tmp_path):
    _, target = _sysctl_repo(tmp_path)
    machine = Machine()
    assert ss.install_sysctl(make(tmp_path, machine, dry_run=True), target)
    assert machine.commands == []


def test_a_failed_sysctl_install_stops_the_step_and_is_not_tracked(tmp_path):
    _, target = _sysctl_repo(tmp_path)
    ctx = make(tmp_path, Machine(failing=[("sudo", "install")]))
    assert not ss.install_sysctl(ctx, target)
    assert ctx.changes.entries() == []


def test_the_root_stow_leaves_sysctl_files_to_the_install_step(tmp_path, on_path):
    machine = Machine()
    assert ss.disable_snapd(make(tmp_path, machine))
    assert "--ignore=sysctl\\.d" in machine.commands[0]
