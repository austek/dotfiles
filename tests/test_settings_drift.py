import json

from dotfiles_setup import settings_drift


def _record(state_dir, settings):
    settings_drift.record_baseline(state_dir, settings_drift.render(settings))


def test_render_is_indented_json_with_trailing_newline():
    assert settings_drift.render({"a": 1}) == '{\n  "a": 1\n}\n'


def test_no_drift_without_a_baseline(tmp_path):
    target = tmp_path / "settings.json"
    target.write_text('{"hand": "edited"}')
    assert settings_drift.drift_diff(target, tmp_path / "state") == ""


def test_no_drift_when_target_is_missing(tmp_path):
    _record(tmp_path / "state", {"a": 1})
    assert settings_drift.drift_diff(tmp_path / "settings.json", tmp_path / "state") == ""


def test_no_drift_when_target_is_a_symlink(tmp_path):
    _record(tmp_path / "state", {"a": 1})
    real = tmp_path / "real.json"
    real.write_text('{"a": 2}')
    target = tmp_path / "settings.json"
    target.symlink_to(real)
    assert settings_drift.drift_diff(target, tmp_path / "state") == ""


def test_no_drift_when_target_matches_the_baseline(tmp_path):
    _record(tmp_path / "state", {"a": 1})
    target = tmp_path / "settings.json"
    target.write_text(settings_drift.render({"a": 1}))
    assert settings_drift.drift_diff(target, tmp_path / "state") == ""


def test_key_order_alone_is_not_drift(tmp_path):
    _record(tmp_path / "state", {"a": 1, "b": 2})
    target = tmp_path / "settings.json"
    target.write_text(json.dumps({"b": 2, "a": 1}))
    assert settings_drift.drift_diff(target, tmp_path / "state") == ""


def test_diff_shows_an_added_and_a_removed_key(tmp_path):
    _record(tmp_path / "state", {"a": 1, "gone": True})
    target = tmp_path / "settings.json"
    target.write_text(json.dumps({"a": 1, "new": True}))
    diff = settings_drift.drift_diff(target, tmp_path / "state")
    assert '-  "gone": true' in diff
    assert '+  "new": true' in diff


def test_non_utf8_target_is_reported_as_drift_instead_of_raising(tmp_path):
    _record(tmp_path / "state", {"a": 1})
    target = tmp_path / "settings.json"
    target.write_bytes(b'{"a": "\xff"}')
    assert settings_drift.drift_diff(target, tmp_path / "state") != ""


def test_invalid_json_in_target_is_reported_as_drift(tmp_path):
    _record(tmp_path / "state", {"a": 1})
    target = tmp_path / "settings.json"
    target.write_text("{not json")
    assert "{not json" in settings_drift.drift_diff(target, tmp_path / "state")

SECRET = "sk-live-0123456789abcdef"


def _drift(tmp_path, before, after_text):
    _record(tmp_path / "state", before)
    target = tmp_path / "settings.json"
    target.write_text(after_text)
    return settings_drift.drift_diff(target, tmp_path / "state")


def test_a_changed_secret_is_drift_but_its_value_is_never_printed(tmp_path):
    diff = _drift(tmp_path, {"env": {"ANTHROPIC_AUTH_TOKEN": "old-value-1"}},
                  json.dumps({"env": {"ANTHROPIC_AUTH_TOKEN": SECRET}}))
    assert '"ANTHROPIC_AUTH_TOKEN"' in diff
    assert SECRET not in diff
    assert "old-value-1" not in diff


def test_an_added_secret_shows_its_key_with_a_redacted_value(tmp_path):
    diff = _drift(tmp_path, {"env": {}}, json.dumps({"env": {"GITHUB_PERSONAL_ACCESS_TOKEN": SECRET}}))
    assert '+    "GITHUB_PERSONAL_ACCESS_TOKEN": "<redacted ' in diff
    assert SECRET not in diff


def test_secrets_are_redacted_at_any_depth_and_in_lists(tmp_path):
    after = {"mcpServers": {"x": {"env": {"API_KEY": SECRET}, "headers": {"Authorization": [SECRET]}}}}
    diff = _drift(tmp_path, {"mcpServers": {}}, json.dumps(after))
    assert SECRET not in diff
    assert '"API_KEY"' in diff


def test_values_of_other_keys_are_still_shown(tmp_path):
    diff = _drift(tmp_path, {"model": "opus"}, json.dumps({"model": "opus[1m]"}))
    assert '+  "model": "opus[1m]"' in diff


def test_a_secret_in_invalid_json_is_redacted_too(tmp_path):
    diff = _drift(tmp_path, {"a": 1}, '{"ANTHROPIC_AUTH_TOKEN": "' + SECRET + '",')
    assert '"ANTHROPIC_AUTH_TOKEN"' in diff
    assert SECRET not in diff
