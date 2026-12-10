from dataclasses import replace
from pathlib import Path

from dotfiles_setup import overlay_forget, plan, state
from dotfiles_setup.result import Err, Ok


def _saved(overlay_root):
    return state.MachineState(
        preset_name="personal", backend="apt", package_file="x", applied_package_names=("jq",),
        overlay_root=overlay_root, created_at="t0", updated_at="t1",
    )


def test_forget_clears_the_saved_overlay_and_keeps_the_rest():
    result = overlay_forget.forget(_saved("/gone/overlay"), detected=None, now="t2")
    assert result == Ok(replace(_saved(None), updated_at="t2"))


def test_forget_refuses_while_an_overlay_is_still_detected():
    result = overlay_forget.forget(_saved("/srv/overlay"), detected=Path("/srv/overlay"), now="t2")
    assert isinstance(result, Err)
    assert "/srv/overlay" in result.error
    assert "Unstow its packages" in result.error


def test_forget_does_not_ask_to_delete_a_different_overlay_that_apply_now_uses():
    result = overlay_forget.forget(_saved("/gone/overlay"), detected=Path("/srv/local-overlay"), now="t2")
    assert isinstance(result, Err)
    assert "already uses the overlay at /srv/local-overlay" in result.error
    assert "delete" not in result.error


def test_a_forgotten_overlay_no_longer_holds_back_removals():
    match overlay_forget.forget(_saved("/gone/overlay"), detected=None, now="t2"):
        case Ok(value=forgotten):
            prior = plan._Prior(forgotten, "personal", None)
            assert prior.missing_overlay() is None
        case Err(error=message):
            raise AssertionError(message)


def test_a_saved_overlay_that_is_missing_holds_back_removals():
    assert plan._Prior(_saved("/gone/overlay"), "personal", None).missing_overlay() == "/gone/overlay"
