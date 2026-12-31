import pytest
from _completion import complete


def _complete(words: list[str], cword: int) -> list[str]:
    return complete("dfctl", "_dfctl_completions", words, cword)


def test_completes_apply_subcommand_by_prefix():
    completions = _complete(["dfctl", "app"], 1)
    assert completions == ["apply"]


def test_completes_setup_subcommand_by_prefix():
    assert _complete(["dfctl", "s"], 1) == ["setup"]


def test_completes_long_options_by_prefix():
    completions = _complete(["dfctl", "apply", "--pre"], 2)
    assert completions == ["--preset"]


def test_completes_preset_values_after_preset_flag():
    completions = _complete(["dfctl", "apply", "--preset", ""], 3)
    assert set(completions) == {"work", "personal", "homelab"}


def test_completes_overlay_clone_subcommand_and_options():
    assert _complete(["dfctl", "ove"], 1) == ["overlay"]
    assert _complete(["dfctl", "overlay", "cl"], 2) == ["clone"]
    assert "--repo" in _complete(["dfctl", "overlay", "clone", "--"], 3)


def test_offers_a_foothold_account_until_one_is_given():
    assert {"all", "main"} <= set(_complete(["dfctl", "foothold", "stop", ""], 3))
    after_one = _complete(["dfctl", "foothold", "stop", "main", ""], 4)
    assert "--dry-run" in after_one
    assert not {"all", "main"} & set(after_one)


def test_completes_preset_equals_form():
    completions = _complete(["dfctl", "apply", "--preset=wo"], 2)
    assert completions == ["--preset=work"]


def test_completes_preset_when_bash_splits_the_equals_sign():
    assert _complete(["dfctl", "apply", "--preset", "=", "wo"], 4) == ["work"]
    assert sorted(_complete(["dfctl", "apply", "--preset", "="], 3)) == ["homelab", "personal", "work"]


@pytest.mark.parametrize(("yes", "no"), [("--system", "--no-system"), ("--remote-control", "--no-remote-control")])
def test_omits_the_opposite_flag_once_one_is_typed(yes, no):
    after_yes = _complete(["dfctl", "apply", yes, "--"], 3)
    after_no = _complete(["dfctl", "apply", no, "--"], 3)
    assert yes in after_yes
    assert no not in after_yes
    assert no in after_no
    assert yes not in after_no


def test_keeps_both_system_flags_when_the_text_sits_inside_one_quoted_word():
    words = ["dfctl", "apply", "--preset", "team --system notes", "--"]
    offered = _complete(words, 4)
    assert "--system" in offered
    assert "--no-system" in offered


def test_completes_nothing_unexpected_for_bare_dash():
    completions = _complete(["dfctl", "apply", "-"], 2)
    assert set(completions) == {"-v", "--verbose", "-vv", "-vvv", "-h", "--help", "--preset", "--dry-run", "--reconfigure", "--force", "--accept-drift", "--upgrade", "--prune", "-y", "--yes", "--system", "--no-system", "--remote-control", "--no-remote-control"}
