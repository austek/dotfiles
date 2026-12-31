from types import SimpleNamespace

from dotfiles_setup.overlay_clone import clone_overlay


def test_clone_overlay_runs_git_clone_with_repo_and_dest(tmp_path):
    calls = []

    def fake_run(argv, **kwargs):
        calls.append((argv, kwargs))

        class _Result:
            returncode = 0
            stdout = ""
            stderr = ""
        return _Result()

    dest = tmp_path / "dotfiles-overlay"
    result = clone_overlay("git@github.com:you/dotfiles-overlay.git", dest, run=fake_run)
    assert result.succeeded
    assert calls == [(
        ["git", "clone", "git@github.com:you/dotfiles-overlay.git", str(dest)],
        {"capture_output": True, "text": True, "errors": "replace"},
    )]


def test_ssh_options_win_over_an_exported_ssh_command(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_SSH_COMMAND", "ssh -i other")
    monkeypatch.setenv("KEPT", "yes")
    seen = {}

    def fake_run(argv, **kwargs):
        seen.update(kwargs["env"])
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    clone_overlay("git@github.com:you/o.git", tmp_path / "o", run=fake_run, ssh_options=("-i", "my key"))
    assert seen["GIT_SSH_COMMAND"] == "ssh -i 'my key'"
    assert seen["KEPT"] == "yes"


def test_clone_overlay_refuses_to_overwrite_existing_dest(tmp_path):
    dest = tmp_path / "dotfiles-overlay"
    dest.mkdir()

    def unexpected_run(argv, **kwargs):
        raise AssertionError("git clone should not run when dest already exists")

    result = clone_overlay("git@github.com:you/dotfiles-overlay.git", dest, run=unexpected_run)
    assert not result.succeeded
    assert "already exists" in result.stdout


def test_clone_overlay_reports_git_failure(tmp_path):
    def failing_run(argv, **kwargs):
        class _Result:
            returncode = 128
            stdout = ""
            stderr = "fatal: repository not found"
        return _Result()

    dest = tmp_path / "dotfiles-overlay"
    result = clone_overlay("git@github.com:you/dotfiles-overlay.git", dest, run=failing_run)
    assert not result.succeeded
    assert result.returncode == 128
    assert "not found" in result.stdout


def test_clone_overlay_refuses_a_dangling_symlink_dest(tmp_path):
    dest = tmp_path / "dotfiles-overlay"
    dest.symlink_to(tmp_path / "missing")

    def unexpected_run(argv, **kwargs):
        raise AssertionError("git clone should not run when dest is a symlink")

    result = clone_overlay("git@github.com:you/dotfiles-overlay.git", dest, run=unexpected_run)
    assert not result.succeeded
    assert "already exists" in result.stdout
