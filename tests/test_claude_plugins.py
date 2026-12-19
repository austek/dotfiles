import json
import subprocess

from dotfiles_setup.claude_plugins import plan_actions, update_claude_plugins
from dotfiles_setup.log import Logger

INSTALLED = [
    {"id": "a@m", "scope": "user"},
    {"id": "a@m", "scope": "project"},
    {"id": "b@m", "scope": "user"},
]
SETTINGS = {
    "extraKnownMarketplaces": {
        "m": {"source": {"source": "github", "repo": "o/m"}},
        "n": {"source": {"source": "github", "repo": "o/n"}},
    },
    "enabledPlugins": {"a@m": True, "c@n": True, "d@n": False},
}
MUTATING = ("install", "uninstall", "update", "disable")


def _fake_run(responses=None, missing=False, raises=None, installed=INSTALLED, marketplaces=({"name": "m"},)):
    calls = []

    def run(argv, **_):
        if missing:
            raise FileNotFoundError("claude")
        calls.append(tuple(argv[2:]))
        if raises and argv[2] == raises:
            raise PermissionError("denied")
        out = {
            ("list", "--json"): json.dumps(installed),
            ("marketplace", "list", "--json"): json.dumps(list(marketplaces)),
        }.get(tuple(argv[2:]), "")
        code, out = (responses or {}).get(argv[2], (0, out))
        return subprocess.CompletedProcess(argv, code, stdout=out, stderr="boom")

    return run, calls


def _labels(settings, registered, installed):
    return [a.label for a in plan_actions(settings, frozenset(registered), tuple(installed))]


def _mutations(calls):
    return [c for c in calls if c[0] in MUTATING or c[:2] in (("marketplace", "add"), ("marketplace", "remove"), ("marketplace", "update"))]


def test_cozempic_is_a_legacy_marketplace_whose_plugins_are_uninstalled_and_which_is_removed():
    labels = _labels(SETTINGS, {"cozempic"}, ["cozempic@cozempic"])
    assert "uninstall cozempic@cozempic" in labels
    assert "remove marketplace cozempic" in labels


def test_plan_does_not_update_builtin_plugins():
    assert _labels(SETTINGS, {"m", "n"}, ["a@m", "c@n", "d@n", "cc-plugin-privacy@builtin"]) == [
        "refresh marketplaces",
        "update a@m",
        "update c@n",
        "update d@n",
    ]


def test_plan_orders_uninstall_remove_add_refresh_install_update():
    assert _labels(SETTINGS, {"m", "claude-skills"}, ["a@m", "b@m", "x@claude-skills"]) == [
        "uninstall b@m",
        "uninstall x@claude-skills",
        "remove marketplace claude-skills",
        "add marketplace n",
        "refresh marketplaces",
        "install c@n",
        "install d@n",
        "disable d@n",
        "update a@m",
    ]


def test_plan_is_idempotent_once_converged():
    assert _labels(SETTINGS, {"m", "n"}, ["a@m", "c@n", "d@n"]) == [
        "refresh marketplaces",
        "update a@m",
        "update c@n",
        "update d@n",
    ]


def test_plan_removes_legacy_marketplace_before_adding_its_replacement():
    labels = _labels(SETTINGS, {"claude-skills"}, [])
    assert labels.index("remove marketplace claude-skills") < labels.index("add marketplace m")


def test_plan_keeps_a_disabled_plugin_installed():
    assert _labels(SETTINGS, {"m", "n"}, ["a@m", "c@n", "d@n"]) == [
        "refresh marketplaces",
        "update a@m",
        "update c@n",
        "update d@n",
    ]


def test_plan_installs_a_missing_disabled_plugin_then_disables_it():
    assert _labels(SETTINGS, {"m", "n"}, ["a@m", "c@n"]) == [
        "refresh marketplaces",
        "install d@n",
        "disable d@n",
        "update a@m",
        "update c@n",
    ]


def test_plan_never_installs_a_builtin_plugin():
    settings = {"enabledPlugins": {"x@builtin": False, "y@builtin": True}}
    assert _labels(settings, set(), []) == ["refresh marketplaces"]


def test_plan_never_installs_or_updates_a_synced_plugin():
    settings = {"enabledPlugins": {"x@synced": False, "y@synced": True}}
    assert _labels(settings, set(), ["z@synced"]) == ["refresh marketplaces"]


def test_failed_install_of_a_disabled_plugin_is_not_followed_by_disable():
    run, calls = _fake_run({"install": (1, "")})
    update_claude_plugins(Logger(dry_run=False), SETTINGS, run=run)
    assert [c for c in calls if c[0] == "disable"] == []


def test_failed_install_sets_a_disabled_plugin_back_to_false_without_running_disable(tmp_path):
    target = tmp_path / "settings.json"
    target.write_text(json.dumps({"enabledPlugins": {"d@n": True}}))
    run, calls = _fake_run({"install": (1, "")})
    update_claude_plugins(Logger(dry_run=False), SETTINGS, run=run, settings_file=target)
    assert json.loads(target.read_text())["enabledPlugins"]["d@n"] is False
    assert [c for c in calls if c[0] == "disable"] == []


def test_failed_install_leaves_an_already_false_settings_file_untouched(tmp_path):
    target = tmp_path / "settings.json"
    target.write_text('{"enabledPlugins": {"d@n": false}}')
    before = target.read_text()
    run, _ = _fake_run({"install": (1, "")})
    update_claude_plugins(Logger(dry_run=False), SETTINGS, run=run, settings_file=target)
    assert target.read_text() == before


def test_a_plugin_re_enabled_by_a_later_install_is_set_back_to_false_at_the_end(tmp_path):
    target = tmp_path / "settings.json"
    target.write_text(json.dumps({"enabledPlugins": {"d@n": True}}))
    run, calls = _fake_run()
    update_claude_plugins(Logger(dry_run=False), SETTINGS, run=run, settings_file=target)
    assert ("disable", "d@n", "--scope", "user") in calls
    assert json.loads(target.read_text())["enabledPlugins"]["d@n"] is False


def test_a_dry_run_never_writes_the_settings_file(tmp_path):
    target = tmp_path / "settings.json"
    target.write_text(json.dumps({"enabledPlugins": {"d@n": True}}))
    before = target.read_text()
    run, _ = _fake_run()
    update_claude_plugins(Logger(dry_run=True), SETTINGS, run=run, settings_file=target)
    assert target.read_text() == before


def test_failed_disable_sets_the_plugin_back_to_false_in_the_settings_file(tmp_path):
    target = tmp_path / "settings.json"
    target.write_text(json.dumps({"enabledPlugins": {"d@n": True}}))
    run, _ = _fake_run({"disable": (1, "")})
    update_claude_plugins(Logger(dry_run=False), SETTINGS, run=run, settings_file=target)
    assert json.loads(target.read_text())["enabledPlugins"]["d@n"] is False


def test_successful_disable_leaves_the_settings_file_alone(tmp_path):
    target = tmp_path / "settings.json"
    target.write_text(json.dumps({"enabledPlugins": {"d@n": False}}))
    before = target.read_text()
    run, _ = _fake_run()
    update_claude_plugins(Logger(dry_run=False), SETTINGS, run=run, settings_file=target)
    assert target.read_text() == before


def test_failed_disable_with_an_unreadable_settings_file_warns_and_continues(tmp_path, capsys):
    run, _ = _fake_run({"disable": (1, "")})
    update_claude_plugins(Logger(dry_run=False), SETTINGS, run=run, settings_file=tmp_path / "missing.json")
    assert "next apply reports drift" in capsys.readouterr().out


def test_plan_leaves_unmanaged_marketplaces_and_their_plugins_alone():
    labels = _labels(SETTINGS, {"m", "n", "other"}, ["a@m", "c@n", "d@n", "z@other"])
    assert labels == ["refresh marketplaces", "update a@m", "update c@n", "update d@n", "update z@other"]


def test_plan_prunes_nothing_when_no_plugin_is_enabled():
    assert _labels({}, {"claude-skills"}, ["b@claude-skills"]) == ["refresh marketplaces", "update b@claude-skills"]


def test_run_applies_the_plan_in_order():
    run, calls = _fake_run()
    update_claude_plugins(Logger(dry_run=False), SETTINGS, run=run)
    assert calls == [
        ("marketplace", "list", "--json"),
        ("list", "--json"),
        ("uninstall", "b@m", "--scope", "user"),
        ("marketplace", "add", "o/n"),
        ("marketplace", "update"),
        ("install", "c@n", "--scope", "user"),
        ("install", "d@n", "--scope", "user"),
        ("disable", "d@n", "--scope", "user"),
        ("update", "a@m", "--scope", "user"),
    ]


def test_dry_run_lists_state_but_mutates_nothing(capsys):
    run, calls = _fake_run()
    update_claude_plugins(Logger(dry_run=True), SETTINGS, run=run)
    out = capsys.readouterr().out
    assert _mutations(calls) == []
    for line in ("Would add marketplace n.", "Would install c@n.", "Would uninstall b@m.", "Would update a@m."):
        assert line in out


def test_missing_claude_is_not_fatal():
    run, calls = _fake_run(missing=True)
    update_claude_plugins(Logger(dry_run=False), SETTINGS, run=run)
    assert _mutations(calls) == []


def test_unlistable_state_skips_sync():
    run, calls = _fake_run({"list": (1, ""), "marketplace": (1, "")})
    update_claude_plugins(Logger(dry_run=False), SETTINGS, run=run)
    assert _mutations(calls) == []


def test_failing_action_continues_with_the_rest():
    run, calls = _fake_run({"install": (1, "")})
    update_claude_plugins(Logger(dry_run=False), SETTINGS, run=run)
    assert ("update", "a@m", "--scope", "user") in calls


def test_every_installed_plugin_is_updated_and_progress_is_logged(capsys):
    many = [{"id": f"p{i}@m", "scope": "user"} for i in range(9)]
    settings = {**SETTINGS, "enabledPlugins": {p["id"]: True for p in many}}
    run, calls = _fake_run(installed=many)
    update_claude_plugins(Logger(dry_run=False, verbosity=1), settings, run=run)
    updated = {c[1] for c in calls if c[0] == "update" and len(c) > 1 and c[1].startswith("p")}
    assert updated == {p["id"] for p in many}
    assert "Running: update p0@m" in capsys.readouterr().out


def test_raising_update_does_not_fail_the_sync(capsys):
    run, calls = _fake_run(raises="update")
    update_claude_plugins(Logger(dry_run=False), SETTINGS, run=run)
    assert ("update", "a@m", "--scope", "user") in calls
    assert "denied" in capsys.readouterr().out
