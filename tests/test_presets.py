import json
from pathlib import Path

import pytest
from dotfiles_setup.presets import Preset, load_preset, package_names, resolve_packages
from dotfiles_setup.result import Err, Ok


def test_package_names_drops_comments_blanks_and_whitespace():
    assert package_names("# c\n\n  git \nzsh\n") == {"git", "zsh"}


def test_load_preset_rejects_path_traversal(tmp_path):
    (tmp_path / "x.json").write_text("{}")
    assert isinstance(load_preset(tmp_path / "presets", "../x"), Err)


def _write_manifest(dir_, name, **fields):
    (dir_ / f"{name}.json").write_text(json.dumps(fields))


def test_load_preset_reads_all_fields(tmp_path):
    _write_manifest(
        tmp_path, "work",
        description="Work machine",
        package_files=["apt_common.txt", "apt_work.txt"],
        backend_overrides={"apt": {"bat": "batcat"}},
        claude_settings="claude_work.json",
        footholds=["main", "burst"],
    )
    preset = load_preset(tmp_path, "work").value
    assert preset == Preset(
        name="work",
        description="Work machine",
        package_files=("apt_common.txt", "apt_work.txt"),
        backend_overrides={"apt": {"bat": "batcat"}},
        claude_settings="claude_work.json",
        footholds=("main", "burst"),
    )


def test_load_preset_defaults_missing_optional_fields(tmp_path):
    _write_manifest(tmp_path, "minimal", package_files=["apt_common.txt"])
    preset = load_preset(tmp_path, "minimal").value
    assert preset.description == ""
    assert preset.backend_overrides == {}
    assert preset.claude_settings is None
    assert preset.footholds == ()


def test_load_preset_returns_err_for_unknown_name(tmp_path):
    assert load_preset(tmp_path, "nonexistent") == Err(f"No preset named 'nonexistent' in {tmp_path}")


def test_resolve_packages_dedupes_and_sorts_across_files(tmp_path):
    (tmp_path / "common.txt").write_text("zsh\ncurl\n# comment\n\n")
    (tmp_path / "extra.txt").write_text("curl\nripgrep\n")
    preset = Preset(
        name="x", description="", package_files=("common.txt", "extra.txt"),
        backend_overrides={}, claude_settings=None,
    )
    assert resolve_packages(tmp_path, preset) == Ok(("curl", "ripgrep", "zsh"))


REPO = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize(("preset", "has_zoom"), [("work", True), ("personal", False), ("homelab", False)])
def test_only_the_work_preset_installs_zoom(preset, has_zoom):
    manifest = load_preset(REPO / "presets", preset).value
    assert ("zoom" in resolve_packages(REPO / "packages", manifest).value) is has_zoom


K8S_TOOLS = {"age", "flux", "helm", "kind", "kubeconform", "kubectl", "sops"}


@pytest.mark.parametrize("preset", ["work", "personal", "homelab"])
def test_every_shipped_preset_installs_the_kubernetes_tools(preset):
    manifest = load_preset(REPO / "presets", preset).value
    assert K8S_TOOLS <= set(resolve_packages(REPO / "packages", manifest).value)


@pytest.mark.parametrize(("preset", "has_bw"), [("personal", True), ("homelab", True), ("work", False)])
def test_only_personal_and_homelab_install_the_bitwarden_cli(preset, has_bw):
    manifest = load_preset(REPO / "presets", preset).value
    assert ("bw" in resolve_packages(REPO / "packages", manifest).value) is has_bw


def test_resolve_packages_returns_err_for_missing_files(tmp_path):
    (tmp_path / "common.txt").write_text("zsh\n")
    preset = Preset(
        name="x", description="", package_files=("common.txt", "nonexistent.txt"),
        backend_overrides={}, claude_settings=None,
    )
    assert resolve_packages(tmp_path, preset) == Err(
        f"Preset 'x' declares missing package file: {tmp_path / 'nonexistent.txt'}"
    )


@pytest.mark.parametrize(("name", "footholds"), [("personal", ("main", "burst")), ("homelab", ("main", "burst")), ("work", ())])
def test_shipped_presets_run_footholds_only_on_personal_and_homelab(name, footholds):
    presets_dir = Path(__file__).resolve().parent.parent / "presets"
    assert load_preset(presets_dir, name).value.footholds == footholds


@pytest.mark.parametrize("footholds", ["main", [1], {"main": True}])
def test_load_preset_rejects_a_footholds_value_that_is_not_a_list_of_names(tmp_path, footholds):
    _write_manifest(tmp_path, "odd", package_files=["apt_common.txt"], footholds=footholds)
    result = load_preset(tmp_path, "odd")
    assert isinstance(result, Err)
    assert "invalid footholds" in result.error
