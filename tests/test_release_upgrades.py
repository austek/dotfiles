import hashlib
import http.client
import io
import tarfile
import zipfile
from types import SimpleNamespace

import pytest
from dotfiles_setup import release_installers as ri
from dotfiles_setup import tools
from dotfiles_setup.log import Logger
from dotfiles_setup.tooling import Tooling, run_command

PROBES = {
    "lazydocker": (["--version"], "Version: {v}\nDate: 2026-04-19T02:51:21Z\n"),
    "istioctl": (["version", "--remote=false"], "client version: {v}\n"),
    "zizmor": (["--version"], "zizmor {v}\n"),
    "kubectl": (["version", "--client"], "Client Version: v{v}\nKustomize Version: v5.8.1\n"),
    "helm": (["version", "--short"], "v{v}+g8346aaa\n"),
    "flux": (["--version"], "flux version {v}\n"),
    "kubeconform": (["-v"], "v{v}\n"),
    "cargo-deny": (["--version"], "cargo-deny {v}\n"),
    "sops": (["--version", "--disable-version-check"], "sops {v}\n"),
    "kind": (["version"], "kind v{v} go1.26.7 linux/amd64\n"),
    "actionlint": (["-version"], "{v}\ninstalled by downloading from release page\n"),
    "gitleaks": (["version"], "{v}\n"),
    "yq": (["--version"], "yq (https://github.com/mikefarah/yq/) version v{v}\n"),
    "chip": (["--version"], "{v}\n"),
    "okta-aws-cli": (["--version"], "okta-aws-cli version {v}\n"),
    "bw": (["--version"], "{v}\n"),
    "uv": (["--version"], "uv {v} (x86_64-unknown-linux-gnu)\n"),
    "awscli": (["--version"], "aws-cli/{v} Python/3.14.8 Linux/7.0.0 exe/x86_64.ubuntu.26\n"),
}


@pytest.fixture(autouse=True)
def x86_64(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setattr("platform.machine", lambda: "x86_64")


class Probe:
    """Answers one exact command with `stdout`; runs `dpkg --compare-versions` for real."""

    def __init__(self, argv=None, stdout=""):
        self.argv = argv
        self.stdout = stdout
        self.commands = []

    def __call__(self, argv, **kwargs):
        self.commands.append(list(argv))
        if argv[:2] == ["dpkg", "--compare-versions"]:
            return run_command(argv, **kwargs)
        stdout = self.stdout if list(argv) == self.argv else ""
        return SimpleNamespace(returncode=0 if list(argv) == self.argv else 1, stdout=stdout, stderr="")


def make(tmp_path, machine, payload=b"new", dry_run=False):
    downloads = []

    def download(url, dest):
        downloads.append(url)
        dest.write_bytes(payload)

    return Tooling(Logger(dry_run=dry_run, verbosity=1), tmp_path, run=machine, download=download), downloads


def executable(path, content="old"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content)
    path.chmod(0o755)
    return path


def archive(spec_kind, names):
    buffer = io.BytesIO()
    if spec_kind == "zip":
        with zipfile.ZipFile(buffer, "w") as out:
            for name in names:
                out.writestr(name, "new")
        return buffer.getvalue()
    with tarfile.open(fileobj=buffer, mode="w:gz") as out:
        for name in names:
            info = tarfile.TarInfo(name)
            info.size = 3
            out.addfile(info, io.BytesIO(b"new"))
    return buffer.getvalue()


def managed(tmp_path, package):
    binary = "aws" if package == "awscli" else ri.SPEC_DATA[package].binary
    return executable(tmp_path / ".local" / "bin" / binary)


def probe(path, package, version):
    args, template = PROBES[package]
    return Probe([str(path), *args], template.format(v=version))


def pinned(package):
    return ri.SPEC_DATA[package].version.removeprefix("v")


def test_every_user_binary_has_a_version_probe_here():
    assert set(PROBES) == {package for package, _ in ri.USER_BINARY_SPECS}


@pytest.mark.parametrize("package", sorted(PROBES))
def test_upgrade_fetches_the_pin_over_an_older_binary(tmp_path, package):
    t, downloads = make(tmp_path, probe(managed(tmp_path, package), package, "0.0.1"))
    ri.upgrade_user_releases(t, {package})
    assert downloads == [ri.SPEC_DATA[package].download_url]


@pytest.mark.parametrize("package", sorted(PROBES))
def test_upgrade_leaves_a_binary_at_the_pin(tmp_path, package):
    t, downloads = make(tmp_path, probe(managed(tmp_path, package), package, pinned(package)))
    ri.upgrade_user_releases(t, {package})
    assert downloads == []


def test_upgrade_never_downgrades_a_newer_binary(tmp_path):
    t, downloads = make(tmp_path, probe(managed(tmp_path, "kubectl"), "kubectl", "99.0.0"))
    ri.upgrade_user_releases(t, {"kubectl"})
    assert downloads == []


def test_an_unreadable_version_is_reported_and_left_alone(tmp_path, capsys):
    managed(tmp_path, "helm")
    t, downloads = make(tmp_path, Probe())
    ri.upgrade_user_releases(t, {"helm"})
    assert downloads == []
    assert "Could not read the installed helm version" in capsys.readouterr().out


def test_upgrade_replaces_both_uv_and_uvx(tmp_path):
    uv = managed(tmp_path, "uv")
    payload = archive("targz", ["uv-x86_64/uv", "uv-x86_64/uvx"])
    t, _ = make(tmp_path, probe(uv, "uv", "0.0.1"), payload=payload)
    ri.upgrade_user_releases(t, {"uv"})
    assert [uv.read_text(), uv.with_name("uvx").read_text()] == ["new", "new"]


def test_a_fresh_uv_install_is_tracked_for_both_executables(tmp_path, monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name: None)
    entries = []
    tracker = SimpleNamespace(track=lambda entry, *, dry_run: entries.append(entry))
    payload = archive("targz", ["uv-x86_64/uv", "uv-x86_64/uvx"])
    t, _ = make(tmp_path, Probe(), payload=payload)
    ri.install_user_binaries(t, {"uv"}, tracker)
    tracked = [e.split("|")[0] for e in entries if e.startswith("BIN_INSTALLED:")]
    assert tracked == [f"BIN_INSTALLED:{tmp_path / '.local/bin' / name}" for name in ("uv", "uvx")]


def test_upgrade_leaves_a_symlink_to_another_copy(tmp_path):
    other = executable(tmp_path / "elsewhere/kubectl")
    link = tmp_path / ".local/bin/kubectl"
    link.parent.mkdir(parents=True)
    link.symlink_to(other)
    t, downloads = make(tmp_path, probe(link, "kubectl", "0.0.1"))
    ri.upgrade_user_releases(t, {"kubectl"})
    assert downloads == []
    assert link.is_symlink()


def test_upgrade_follows_the_aws_link_into_its_own_tree(tmp_path):
    real = executable(tmp_path / ".local/aws-cli/v2/current/bin/aws")
    link = tmp_path / ".local/bin/aws"
    link.parent.mkdir(parents=True)
    link.symlink_to(real)
    t, downloads = make(tmp_path, probe(link, "awscli", "0.0.1"))
    ri.upgrade_user_releases(t, {"awscli"})
    assert downloads == [ri.SPEC_DATA["awscli"].download_url]


def test_a_failed_uvx_write_leaves_uv_old_so_the_next_upgrade_retries(tmp_path):
    uv = managed(tmp_path, "uv")
    uv.with_name("uvx").mkdir()
    payload = archive("targz", ["uv-x86_64/uv", "uv-x86_64/uvx"])
    t, downloads = make(tmp_path, probe(uv, "uv", "0.0.1"), payload=payload)
    ri.upgrade_user_releases(t, {"uv"})
    assert uv.read_text() == "old"
    assert len(downloads) == 1


def test_a_half_done_fresh_uv_install_leaves_no_untracked_uvx(tmp_path, monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name: None)
    t, _ = make(tmp_path, Probe(), payload=archive("targz", ["uv-x86_64/uvx"]))
    ri.install_user_binaries(t, {"uv"})
    assert list((tmp_path / ".local/bin").iterdir()) == []


def test_upgrade_leaves_a_uvx_link_to_another_copy(tmp_path):
    uv = managed(tmp_path, "uv")
    other = executable(tmp_path / "elsewhere/uvx")
    uv.with_name("uvx").symlink_to(other)
    payload = archive("targz", ["uv-x86_64/uv", "uv-x86_64/uvx"])
    entries = []
    tracker = SimpleNamespace(track=lambda entry, *, dry_run: entries.append(entry))
    t, _ = make(tmp_path, probe(uv, "uv", "0.0.1"), payload=payload)
    ri.upgrade_user_releases(t, {"uv"})
    ri._uv_tracking(t, dict(ri.RELEASE_SPECS)["uv"], tracker)()
    assert uv.read_text() == "new"
    assert uv.with_name("uvx").is_symlink()
    assert [e.split("|")[0] for e in entries] == [f"BIN_INSTALLED:{uv}"]


def test_a_uv_elsewhere_on_path_is_not_installed_again(tmp_path, monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/uv")
    t, downloads = make(tmp_path, Probe())
    ri.install_release(t, dict(ri.RELEASE_SPECS)["uv"])
    assert downloads == []


def sonar_path(tmp_path):
    return tmp_path / ".local/share/sonarqube-cli/bin/sonar"


def sonar_probe(tmp_path, version):
    return Probe([str(sonar_path(tmp_path)), "--version"], f"{version}\n")


def test_sonarqube_cli_installs_into_its_own_tree(tmp_path, monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name: None)
    t, downloads = make(tmp_path, Probe())
    ri.install_release(t, dict(ri.RELEASE_SPECS)["sonarqube-cli"])
    assert downloads == [ri.SPEC_DATA["sonarqube-cli"].download_url]
    assert sonar_path(tmp_path).stat().st_mode & 0o777 == 0o755


def test_upgrade_repairs_a_broken_sonar_while_another_copy_is_on_path(tmp_path, monkeypatch):
    broken = executable(sonar_path(tmp_path))
    broken.chmod(0o644)
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}")
    t, downloads = make(tmp_path, Probe())
    ri.upgrade_user_releases(t, {"sonarqube-cli"})
    assert downloads == [ri.SPEC_DATA["sonarqube-cli"].download_url]


def test_a_fresh_sonar_install_is_tracked_for_rollback(tmp_path, monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name: None)
    entries = []
    tracker = SimpleNamespace(track=lambda entry, *, dry_run: entries.append(entry))
    t, _ = make(tmp_path, Probe())
    tools.install_tools(t, {"sonarqube-cli"}, tracker)
    tracked = [e.split("|")[0] for e in entries]
    assert tracked == [f"BIN_INSTALLED:{path}" for path in (sonar_path(tmp_path), pin_file(tmp_path))]


def pin_file(tmp_path):
    return sonar_path(tmp_path).with_name("pinned-version")


@pytest.mark.parametrize(
    ("recorded_content", "fetched"),
    [
        pytest.param("old", 1, id="record-of-this-binary"),
        pytest.param("another binary", 0, id="record-of-a-replaced-binary"),
        pytest.param(None, 0, id="no-record"),
    ],
)
def test_a_sonar_pin_that_changes_only_the_build_is_applied_to_the_recorded_binary(tmp_path, recorded_content, fetched):
    executable(sonar_path(tmp_path))
    version = ".".join(ri.SPEC_DATA["sonarqube-cli"].version.split(".")[:3])
    if recorded_content:
        digest = hashlib.sha256(recorded_content.encode()).hexdigest()
        pin_file(tmp_path).write_text(f"{version}.1 {digest}")
    t, downloads = make(tmp_path, sonar_probe(tmp_path, version))
    ri.upgrade_user_releases(t, {"sonarqube-cli"})
    assert len(downloads) == fetched


def test_a_sonar_install_records_the_full_version_of_the_binary_it_wrote(tmp_path, monkeypatch):
    monkeypatch.setattr("shutil.which", lambda name: None)
    pin = ri.SPEC_DATA["sonarqube-cli"].version
    t, _ = make(tmp_path, sonar_probe(tmp_path, ".".join(pin.split(".")[:3])))
    ri.install_release(t, dict(ri.RELEASE_SPECS)["sonarqube-cli"])
    assert ri._sonar_version(t, sonar_path(tmp_path)) == pin


@pytest.mark.parametrize(
    "error", [http.client.IncompleteRead(b""), OSError("disk full"), UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad")],
)
def test_a_failed_upgrade_is_logged_and_the_next_one_still_runs(tmp_path, capsys, error):
    machine = probe(managed(tmp_path, "yq"), "yq", "4.0.0")
    managed(tmp_path, "helm")

    def run(argv, **kwargs):
        if argv[0].endswith("helm"):
            return SimpleNamespace(returncode=0, stdout="v0.0.1\n", stderr="")
        return machine(argv, **kwargs)

    attempts = []

    def download(url, dest):
        attempts.append(url)
        raise error

    t = Tooling(Logger(dry_run=False, verbosity=1), tmp_path, run=run, download=download)
    ri.upgrade_user_releases(t, {"helm", "yq"})
    assert len(attempts) == 2
    assert "helm" in capsys.readouterr().err


def test_unreadable_version_output_does_not_stop_the_upgrade(tmp_path, capsys):
    managed(tmp_path, "helm")

    def run(argv, **kwargs):
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad byte")

    t, downloads = make(tmp_path, run)
    ri.upgrade_user_releases(t, {"helm"})
    assert downloads == []
    assert "bad byte" in capsys.readouterr().out


def test_upgrade_swaps_the_toolbox_folder_without_writing_over_running_files(tmp_path):
    root = toolbox(tmp_path, "1.0.0.1")
    running = tmp_path / "running"
    running.hardlink_to(root / "bin/jetbrains-toolbox")
    t, _ = make(tmp_path, Probe(), payload=archive("targz", ["tb/bin/jetbrains-toolbox"]))
    ri.upgrade_user_releases(t, {"jetbrains-toolbox"})
    assert running.read_text() == "old"
    assert (root / "bin/jetbrains-toolbox").read_text() == "new"
    assert sorted(p.name for p in root.iterdir()) == ["bin", "state.json"]


def ijhttp_upgrade(tmp_path, launcher):
    machine = Probe([str(launcher), "--version"], "IntelliJ HTTP Client 2025.1\nBuild: 251.1.1\n")
    t, _ = make(tmp_path, machine, payload=archive("zip", ["ijhttp/ijhttp", "ijhttp/lib/new.jar"]))
    ri.upgrade_user_releases(t, {"ijhttp"})


def test_a_failed_ijhttp_swap_keeps_the_old_install_and_says_why(tmp_path, monkeypatch, capsys):
    launcher = executable(tmp_path / ".local/share/ijhttp/ijhttp")

    def fail(self, target):
        raise OSError("swap refused")

    monkeypatch.setattr("pathlib.Path.replace", fail)
    ijhttp_upgrade(tmp_path, launcher)
    assert launcher.read_text() == "old"
    assert "swap refused" in capsys.readouterr().err


def test_a_symlinked_ijhttp_folder_is_left_alone(tmp_path, capsys):
    real = executable(tmp_path / "mine/ijhttp")
    tree = tmp_path / ".local/share/ijhttp"
    tree.parent.mkdir(parents=True)
    tree.symlink_to(real.parent)
    ijhttp_upgrade(tmp_path, tree / "ijhttp")
    assert tree.is_symlink()
    assert real.read_text() == "old"
    assert [p.name for p in tree.parent.iterdir()] == ["ijhttp"]
    assert "symlink" in capsys.readouterr().err


def test_a_sonar_whose_pin_cannot_be_written_is_still_tracked(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("shutil.which", lambda name: None)
    pin_file(tmp_path).mkdir(parents=True)
    entries = []
    tracker = SimpleNamespace(track=lambda entry, *, dry_run: entries.append(entry))
    t, _ = make(tmp_path, Probe())
    tools.install_tools(t, {"sonarqube-cli"}, tracker)
    assert [e.split("|")[0] for e in entries] == [f"BIN_INSTALLED:{sonar_path(tmp_path)}"]
    assert "pinned-version" in capsys.readouterr().out


def test_a_failed_swap_leaves_no_staged_copy(tmp_path, monkeypatch):
    launcher = executable(tmp_path / ".local/share/ijhttp/ijhttp")

    def fail(self, target):
        raise OSError("swap refused")

    monkeypatch.setattr("pathlib.Path.replace", fail)
    ijhttp_upgrade(tmp_path, launcher)
    assert [p.name for p in launcher.parent.parent.iterdir()] == ["ijhttp"]


def test_an_interrupted_swap_restores_the_old_tree(tmp_path, monkeypatch):
    launcher = executable(tmp_path / ".local/share/ijhttp/ijhttp")

    def interrupt(self, target):
        raise KeyboardInterrupt

    source = executable(tmp_path / "source/ijhttp", "new").parent
    monkeypatch.setattr("pathlib.Path.replace", interrupt)
    with pytest.raises(KeyboardInterrupt):
        ri._replace_tree(source, launcher)
    assert launcher.read_text() == "old"
    assert [p.name for p in launcher.parent.parent.iterdir()] == ["ijhttp"]


def test_a_failed_retry_restores_the_only_copy_a_killed_swap_left(tmp_path):
    launcher = tmp_path / ".local/share/ijhttp/ijhttp"
    executable(launcher.parent.with_name(".ijhttp.dfctl-old") / "ijhttp")
    with pytest.raises(OSError):
        ri._replace_tree(tmp_path / "missing-source", launcher)
    assert launcher.read_text() == "old"


def test_a_symlinked_toolbox_folder_is_left_alone(tmp_path, capsys):
    root = toolbox(tmp_path, "1.0.0.1")
    other = tmp_path / "mine"
    root.rename(other)
    root.symlink_to(other)
    extra = executable(other / "bin/extra")
    t, _ = make(tmp_path, Probe(), payload=archive("targz", ["tb/bin/jetbrains-toolbox"]))
    ri.upgrade_user_releases(t, {"jetbrains-toolbox"})
    assert extra.exists()
    assert (other / "bin/jetbrains-toolbox").read_text() == "old"
    assert "symlink" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("folder", "launcher"),
    [
        pytest.param("sonarqube-cli/bin", "sonar", id="bin-folder"),
        pytest.param("sonarqube-cli", "bin/sonar", id="parent-folder"),
    ],
)
def test_a_symlinked_sonar_folder_is_left_alone(tmp_path, capsys, folder, launcher):
    real = executable(tmp_path / "mine" / launcher)
    link = tmp_path / ".local/share" / folder
    link.parent.mkdir(parents=True)
    link.symlink_to(tmp_path / "mine")
    t, _ = make(tmp_path, sonar_probe(tmp_path, "1.11.0"))
    ri.upgrade_user_releases(t, {"sonarqube-cli"})
    assert real.read_text() == "old"
    assert [p.name for p in real.parent.iterdir()] == ["sonar"]
    assert "symlink" in capsys.readouterr().err


def test_a_swap_keeps_a_backup_you_made_beside_the_tree(tmp_path):
    launcher = executable(tmp_path / ".local/share/ijhttp/ijhttp")
    backups = [executable(launcher.parent.with_name(f"ijhttp.{suffix}") / "keep") for suffix in ("old", "new")]
    ijhttp_upgrade(tmp_path, launcher)
    assert launcher.read_text() == "new"
    assert all(backup.exists() for backup in backups)


def test_a_wanted_tool_installed_elsewhere_is_reported(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}")
    t, downloads = make(tmp_path, Probe())
    ri.upgrade_user_releases(t, {"yq"})
    assert downloads == []
    assert "/usr/bin/yq" in capsys.readouterr().out


def test_upgrade_fetches_the_pin_over_an_older_sonar(tmp_path):
    executable(sonar_path(tmp_path))
    t, downloads = make(tmp_path, sonar_probe(tmp_path, "1.11.0"))
    ri.upgrade_user_releases(t, {"sonarqube-cli"})
    assert downloads == [ri.SPEC_DATA["sonarqube-cli"].download_url]
    assert sonar_path(tmp_path).read_text() == "new"


def test_a_sonar_without_its_build_number_counts_as_at_the_pin(tmp_path):
    executable(sonar_path(tmp_path))
    version = ".".join(ri.SPEC_DATA["sonarqube-cli"].version.split(".")[:3])
    t, downloads = make(tmp_path, sonar_probe(tmp_path, version))
    ri.upgrade_user_releases(t, {"sonarqube-cli"})
    assert downloads == []


def toolbox(tmp_path, version):
    root = tmp_path / ".local/share/JetBrains/Toolbox"
    executable(root / "bin/jetbrains-toolbox")
    if version:
        (root / "state.json").write_text(f'{{"appVersion": "{version}"}}')
    return root


@pytest.mark.parametrize(("version", "fetched"), [("1.0.0.1", 1), ("99.0.0.1", 0), ("", 0)])
def test_upgrade_reads_the_toolbox_version_from_its_state_file(tmp_path, version, fetched):
    toolbox(tmp_path, version)
    t, downloads = make(tmp_path, Probe(), payload=archive("targz", ["tb/bin/jetbrains-toolbox"]))
    ri.upgrade_user_releases(t, {"jetbrains-toolbox"})
    assert len(downloads) == fetched


def test_upgrade_replaces_the_ijhttp_tree_without_keeping_old_jars(tmp_path):
    launcher = executable(tmp_path / ".local/share/ijhttp/ijhttp")
    stale = executable(launcher.parent / "lib/old.jar")
    machine = Probe([str(launcher), "--version"], "IntelliJ HTTP Client 2025.1\nBuild: 251.1.1\n")
    t, _ = make(tmp_path, machine, payload=archive("zip", ["ijhttp/ijhttp", "ijhttp/lib/new.jar"]))
    ri.upgrade_user_releases(t, {"ijhttp"})
    assert not stale.exists()
    assert (launcher.parent / "lib/new.jar").is_file()
    assert [p.name for p in launcher.parent.parent.iterdir()] == ["ijhttp"]


def test_a_dry_run_upgrade_downloads_nothing(tmp_path, capsys):
    t, downloads = make(tmp_path, probe(managed(tmp_path, "yq"), "yq", "4.0.0"), dry_run=True)
    ri.upgrade_user_releases(t, {"yq"})
    assert downloads == []
    assert "Would upgrade yq from v4.0.0" in capsys.readouterr().out
