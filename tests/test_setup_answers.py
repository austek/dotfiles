import stat

import pytest
from dotfiles_setup.setup_answers import SavedAnswers, load_answers, save_answers


@pytest.mark.parametrize("answers", [
    SavedAnswers("work", "work.pub", remote_control=True, state_stamp="t1"),
    SavedAnswers("work", "skip", remote_control=False, state_stamp="t1"),
    SavedAnswers(state_stamp="t1"),
])
def test_saved_answers_are_read_back(tmp_path, answers):
    state_dir = tmp_path / "new" / "dotfiles"
    save_answers(state_dir, answers)
    assert load_answers(state_dir, "t1") == answers
    assert stat.S_IMODE((state_dir / "setup.json").stat().st_mode) == 0o600


@pytest.mark.parametrize(("saved_with", "now"), [("t1", "t2"), (None, "t1"), ("t1", None)])
def test_a_later_apply_leaves_only_the_key(tmp_path, saved_with, now):
    save_answers(tmp_path, SavedAnswers("work", "work.pub", remote_control=True, state_stamp=saved_with))
    assert load_answers(tmp_path, now) == SavedAnswers(key="work.pub")


@pytest.mark.parametrize("content", [
    None, "", "{", "[]", '{"preset": 3}', '{"key": ["a"]}', '{"remote_control": "no"}', '{"other": "x"}', b"\xff",
])
def test_a_missing_or_damaged_file_reads_as_no_answers(tmp_path, content):
    if content is not None:
        raw = content if isinstance(content, bytes) else content.encode()
        (tmp_path / "setup.json").write_bytes(raw)
    assert load_answers(tmp_path, None) == SavedAnswers()
