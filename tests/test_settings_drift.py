import json
import re

import pytest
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


def test_invalid_json_in_target_is_reported_as_drift_without_its_text(tmp_path):
    _record(tmp_path / "state", {"a": 1})
    target = tmp_path / "settings.json"
    target.write_text("{not json")
    diff = settings_drift.drift_diff(target, tmp_path / "state")
    assert "<unparsable settings with secrets redacted, <redacted sha256:" in diff
    assert "{not json" not in diff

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
    assert "<unparsable settings with secrets redacted, <redacted sha256:" in diff
    assert SECRET not in diff


def test_an_unterminated_secret_string_is_never_printed(tmp_path):
    diff = _drift(tmp_path, {"a": 1}, '{"ANTHROPIC_AUTH_TOKEN": "' + SECRET + '\n}')
    assert diff != ""
    assert SECRET not in diff


def test_an_escaped_secret_key_in_invalid_json_is_never_printed(tmp_path):
    diff = _drift(tmp_path, {"a": 1}, '{"\\u0074oken": "hunter2')
    assert diff != ""
    assert "hunter2" not in diff


def test_a_non_string_secret_in_invalid_json_is_never_printed(tmp_path):
    diff = _drift(tmp_path, {"a": 1}, '{"api_key": 123456789, ')
    assert "123456789" not in diff


def test_a_fingerprint_collision_still_reports_drift(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_drift, "_fingerprint", lambda _value: "<redacted sha256:same>")
    diff = _drift(tmp_path, {"env": {"API_KEY": "old-value-1"}}, json.dumps({"env": {"API_KEY": SECRET}}))
    assert diff == settings_drift.REDACTED_CHANGE


def test_a_boolean_replacing_an_equal_number_is_drift(tmp_path):
    assert _drift(tmp_path, {"a": 1}, json.dumps({"a": True})) != ""


def test_a_matching_target_with_a_secret_is_not_drift(tmp_path):
    settings = {"env": {"ANTHROPIC_AUTH_TOKEN": SECRET}}
    assert _drift(tmp_path, settings, json.dumps(settings, indent=4)) == ""


def test_a_credential_inside_a_value_of_another_key_is_redacted(tmp_path):
    command = f"curl -H 'Authorization: Bearer {SECRET}' https://example.test"
    diff = _drift(tmp_path, {"hooks": []}, json.dumps({"hooks": [{"command": command}]}))
    assert '"command": "<redacted ' in diff
    assert SECRET not in diff


def test_a_hyphenated_api_key_is_redacted(tmp_path):
    diff = _drift(tmp_path, {"env": {"api-key": "old-value-1"}}, json.dumps({"env": {"api-key": SECRET}}))
    assert SECRET not in diff
    assert "old-value-1" not in diff


@pytest.mark.parametrize("command", [
    f"ANTHROPIC_AUTH_TOKEN={SECRET} claude",
    f"OPENAI_API_KEY={SECRET} run",
    f"tool --api-key={SECRET}",
    f"password: {SECRET}",
    f"env 'API_KEY'={SECRET} command",
    f"""curl -d '{{"api_key":"{SECRET}"}}' https://example.test""",
])
def test_a_credential_assigned_to_a_secret_name_inside_a_command_is_redacted(tmp_path, command):
    diff = _drift(tmp_path, {"hooks": []}, json.dumps({"hooks": [{"command": command}]}))
    assert SECRET not in diff


def test_a_url_or_a_plain_assignment_inside_a_command_still_prints(tmp_path):
    command = "LANG=C curl https://example.test"
    diff = _drift(tmp_path, {"hooks": []}, json.dumps({"hooks": [{"command": command}]}))
    assert f'"command": "{command}"' in diff


def test_a_plain_value_of_another_key_still_prints(tmp_path):
    diff = _drift(tmp_path, {"hooks": []}, json.dumps({"hooks": [{"command": "echo hello"}]}))
    assert '"command": "echo hello"' in diff


def test_a_repeated_key_is_drift_and_hides_both_values(tmp_path):
    settings = {"env": {"API_KEY": SECRET}}
    diff = _drift(tmp_path, settings, '{"env": {"API_KEY": "' + SECRET + '", "API_KEY": "other-value-2"}}')
    assert diff != ""
    assert SECRET not in diff
    assert "other-value-2" not in diff


def test_the_fingerprint_is_keyed_so_a_guessed_secret_cannot_be_checked(tmp_path):
    import hashlib
    diff = _drift(tmp_path, {"env": {}}, json.dumps({"env": {"API_KEY": SECRET}}))
    plain = hashlib.sha256(json.dumps(SECRET).encode()).hexdigest()[:16]
    assert plain not in diff


def test_the_fingerprint_keeps_sixteen_hex_digits(tmp_path):
    diff = _drift(tmp_path, {"env": {}}, json.dumps({"env": {"API_KEY": SECRET}}))
    assert re.search(r"<redacted sha256:[0-9a-f]{16}>", diff)
