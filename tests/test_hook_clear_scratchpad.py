import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from hook_support import load_hook, run_hook

hook = load_hook("clear_scratchpad.py")
SESSION = "072a3fde-85f8-4d2e-b7aa-b2955900b1a0"
needs_proc = pytest.mark.skipif(not Path("/proc/self/cwd").exists(), reason="the check reads /proc")


@pytest.fixture
def scratchpad(tmp_path):
    path = tmp_path / f"claude-{os.getuid()}" / "-project" / SESSION / "scratchpad"
    (path / "target").mkdir(parents=True)
    (path / "target" / "artifact").write_text("x")
    return path


def payload(path, **extra):
    return {"session_id": SESSION, "reason": "clear", "scratchpad_dir": str(path), **extra}


def clear(path, home, **extra):
    run_hook("clear_scratchpad.py", payload(path, **extra), home)


def wait_until_empty(directory):
    deadline = time.monotonic() + 5
    while list(directory.iterdir()) and time.monotonic() < deadline:
        time.sleep(0.02)
    return list(directory.iterdir())


def test_clear_deletes_the_scratchpad_and_nothing_beside_it(scratchpad, tmp_path):
    neighbour = scratchpad.parent.parent / "other-session" / "scratchpad"
    neighbour.mkdir(parents=True)
    clear(scratchpad, tmp_path)
    assert wait_until_empty(scratchpad.parent) == []
    assert neighbour.is_dir()


@pytest.mark.parametrize("reason", ["resume", "logout", "prompt_input_exit", "other"])
def test_other_reasons_keep_the_scratchpad(scratchpad, tmp_path, reason):
    clear(scratchpad, tmp_path, reason=reason)
    assert (scratchpad / "target" / "artifact").is_file()


def test_another_sessions_scratchpad_is_kept(scratchpad, tmp_path):
    clear(scratchpad, tmp_path, session_id="other-session")
    assert (scratchpad / "target" / "artifact").is_file()


@needs_proc
def test_a_scratchpad_in_use_is_kept(scratchpad, tmp_path):
    with subprocess.Popen(["sleep", "30"], cwd=scratchpad / "target") as process:
        try:
            clear(scratchpad, tmp_path)
            assert (scratchpad / "target" / "artifact").is_file()
        finally:
            process.kill()


@needs_proc
def test_a_scratchpad_with_a_file_open_elsewhere_is_kept(scratchpad, tmp_path):
    with (scratchpad / "log").open("w") as log, subprocess.Popen(["sleep", "30"], cwd="/", stdout=log) as process:
        log.close()
        try:
            clear(scratchpad, tmp_path)
            assert (scratchpad / "target" / "artifact").is_file()
        finally:
            process.kill()


@needs_proc
def test_a_scratchpad_with_a_running_program_is_kept(scratchpad, tmp_path):
    program = shutil.copy(shutil.which("sleep"), scratchpad / "sleep")
    with subprocess.Popen([program, "30"], cwd="/") as process:
        try:
            clear(scratchpad, tmp_path)
            assert (scratchpad / "target" / "artifact").is_file()
        finally:
            process.kill()


def test_the_tasks_folder_of_the_session_is_kept(scratchpad, tmp_path):
    tasks = scratchpad.parent / "tasks"
    tasks.mkdir()
    (tasks / "job.output").write_text("x")
    clear(scratchpad, tmp_path)
    deadline = time.monotonic() + 5
    while list(scratchpad.parent.iterdir()) != [tasks] and time.monotonic() < deadline:
        time.sleep(0.02)
    assert list(scratchpad.parent.iterdir()) == [tasks]
    assert (tasks / "job.output").is_file()


def test_a_scratchpad_below_a_symlinked_session_directory_is_kept(scratchpad):
    session = scratchpad.parent
    real = session.rename(session.with_name("real-session"))
    session.symlink_to(real)
    assert scratchpad.is_dir()
    assert hook.deletable(payload(scratchpad)) is None


def test_a_scratchpad_of_another_user_is_kept(scratchpad):
    root = scratchpad.parents[2]
    other = root.rename(root.with_name(f"claude-{os.getuid() + 1}"))
    assert hook.deletable(payload(other / scratchpad.relative_to(root))) is None


@pytest.mark.parametrize("text", ["", "not json", "[]", "null"])
def test_malformed_input_is_ignored(text, capsys):
    hook.handle(text)
    assert capsys.readouterr() == ("", "")


def test_read_only_directories_are_deleted_and_symlink_targets_are_untouched(scratchpad, tmp_path):
    outside = tmp_path / "outside"
    outside.mkdir()
    outside.chmod(0o555)
    (scratchpad / "link").symlink_to(outside)
    (scratchpad / "target").chmod(0o555)
    clear(scratchpad, tmp_path)
    assert wait_until_empty(scratchpad.parent) == []
    assert outside.stat().st_mode & 0o777 == 0o555


def test_a_read_only_scratchpad_is_deleted(scratchpad, tmp_path):
    scratchpad.chmod(0o555)
    clear(scratchpad, tmp_path)
    assert wait_until_empty(scratchpad.parent) == []


def test_a_directory_whose_mode_cannot_change_does_not_stop_the_deletion(scratchpad, monkeypatch):
    def refuse(*_):
        raise PermissionError

    monkeypatch.setattr(hook.os, "chmod", refuse)
    hook.delete_tree(str(scratchpad))
    assert not scratchpad.exists()


def test_a_symlinked_scratchpad_is_kept(tmp_path, scratchpad):
    link = scratchpad.parent.parent / "linked" / "scratchpad"
    link.parent.mkdir()
    link.symlink_to(scratchpad)
    clear(link, tmp_path, session_id="linked")
    assert (scratchpad / "target" / "artifact").is_file()


@pytest.mark.parametrize("tail", ["notes", "scratchpad/target"])
def test_only_a_scratchpad_directory_qualifies(scratchpad, tail):
    path = scratchpad.parent / tail
    path.mkdir(exist_ok=True)
    assert hook.deletable(payload(path)) is None


def test_a_scratchpad_outside_the_claude_temp_directory_is_kept(tmp_path):
    path = tmp_path / "elsewhere" / "-project" / SESSION / "scratchpad"
    path.mkdir(parents=True)
    assert hook.deletable(payload(path)) is None


def test_a_payload_without_a_scratchpad_is_ignored(tmp_path):
    assert hook.deletable({"session_id": SESSION, "reason": "clear"}) is None
    assert hook.deletable(payload(tmp_path / f"claude-{os.getuid()}" / "-project" / SESSION / "scratchpad")) is None
