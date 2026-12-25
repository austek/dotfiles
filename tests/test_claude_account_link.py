import os
import shutil
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "bin" / "claude-account-link"
SYSTEM_PATH = "/usr/bin:/bin"


def _home(tmp_path: Path) -> Path:
    claude = tmp_path / ".claude"
    (claude / "projects").mkdir(parents=True)
    (claude / "backups").mkdir()
    for name in ("settings.json", ".credentials.json", ".hidden", "..odd"):
        (claude / name).write_text(name)
    return claude


def _run(tmp_path: Path, *args: str, path: str = SYSTEM_PATH) -> subprocess.CompletedProcess:
    return subprocess.run(
        [str(SCRIPT), *args], env={"HOME": str(tmp_path), "PATH": path}, capture_output=True, text=True, check=False,
    )


def _link(tmp_path: Path) -> subprocess.CompletedProcess:
    result = _run(tmp_path, "work")
    assert result.returncode == 0, result.stderr
    return result


def test_makes_links_and_prints_the_named_dir(tmp_path):
    claude = _home(tmp_path)
    result = _run(tmp_path, "work2")
    assert (result.returncode, result.stdout.strip()) == (0, str(tmp_path / ".claude-work2"))
    assert (tmp_path / ".claude-work2" / "settings.json").resolve() == (claude / "settings.json").resolve()


def test_rejects_every_unusable_name(tmp_path):
    for name in ["", "main", "Bad", "-x", "_x", "a/b", "a b", "a/../../t\nok", "ok\n"]:
        result = _run(tmp_path, name)
        assert result.returncode == 2, repr(name)
    assert [p.name for p in tmp_path.iterdir()] == []


def test_links_everything_except_the_login(tmp_path):
    claude = _home(tmp_path)
    _link(tmp_path)
    account = tmp_path / ".claude-work"
    assert sorted(p.name for p in account.iterdir()) == ["..odd", ".hidden", "projects", "settings.json"]
    assert all((account / p.name).resolve() == p.resolve() for p in account.iterdir())
    assert (account / "settings.json").resolve() == claude / "settings.json"


def test_keeps_the_accounts_login_and_account_file(tmp_path):
    _home(tmp_path)
    account = tmp_path / ".claude-work"
    account.mkdir()
    (account / ".credentials.json").write_text("work-login")
    (account / ".claude.json").write_text("work-account")
    _link(tmp_path)
    assert (account / ".credentials.json").read_text() == "work-login"
    assert (account / ".claude.json").read_text() == "work-account"


def test_replaces_a_file_written_over_a_link(tmp_path):
    claude = _home(tmp_path)
    account = tmp_path / ".claude-work"
    account.mkdir()
    (account / "settings.json").write_text("written over the link")
    _link(tmp_path)
    assert (account / "settings.json").is_symlink()
    assert (account / "settings.json").read_text() == (claude / "settings.json").read_text()


def test_picks_up_new_entries_and_drops_dangling_links(tmp_path):
    claude = _home(tmp_path)
    _link(tmp_path)
    (claude / ".hidden").unlink()
    (claude / "plugins").mkdir()
    _link(tmp_path)
    assert sorted(p.name for p in (tmp_path / ".claude-work").iterdir()) == ["..odd", "plugins", "projects", "settings.json"]


def test_leaves_a_dangling_link_it_did_not_make(tmp_path):
    _home(tmp_path)
    account = tmp_path / ".claude-work"
    account.mkdir()
    (account / "mine").symlink_to(tmp_path / "gone")
    _link(tmp_path)
    assert (account / "mine").is_symlink()


def test_leaves_a_real_directory_alone_with_a_warning(tmp_path):
    _home(tmp_path)
    own = tmp_path / ".claude-work" / "projects"
    own.mkdir(parents=True)
    (own / "session.jsonl").write_text("work")
    result = _link(tmp_path)
    assert not own.is_symlink()
    assert (own / "session.jsonl").read_text() == "work"
    assert "work keeps its own copy" in result.stderr


def test_never_shares_an_account_file_found_in_the_main_config_dir(tmp_path):
    claude = _home(tmp_path)
    (claude / ".claude.json").write_text("main-account")
    account = tmp_path / ".claude-work"
    account.mkdir()
    (account / ".claude.json").write_text("work-account")
    _link(tmp_path)
    assert not (account / ".claude.json").is_symlink()
    assert (account / ".claude.json").read_text() == "work-account"


def test_many_launches_at_once_all_succeed_and_never_touch_the_main_dir(tmp_path):
    claude = _home(tmp_path)
    for n in range(40):
        (claude / f"dir{n}").mkdir()
    before = sorted(p.relative_to(claude) for p in claude.rglob("*"))
    env = {"HOME": str(tmp_path), "PATH": SYSTEM_PATH}
    for _ in range(3):
        procs = [
            subprocess.Popen([str(SCRIPT), "work"], env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            for _ in range(16)
        ]
        assert [p.wait() for p in procs] == [0] * 16
    assert sorted(p.relative_to(claude) for p in claude.rglob("*")) == before
    account = tmp_path / ".claude-work"
    assert all(p.is_symlink() for p in account.iterdir())
    assert len(list(account.iterdir())) == 44


def test_leaves_a_correct_link_alone(tmp_path):
    _home(tmp_path)
    _link(tmp_path)
    link = tmp_path / ".claude-work" / "settings.json"
    os.utime(link, ns=(0, 0), follow_symlinks=False)
    _link(tmp_path)
    assert link.lstat().st_mtime_ns == 0


def test_refuses_an_account_dir_that_is_the_main_dir(tmp_path):
    _home(tmp_path)
    (tmp_path / ".claude-work").symlink_to(tmp_path / ".claude")
    result = _run(tmp_path, "work")
    assert result.returncode == 1
    assert "make it a separate directory" in result.stderr
    assert sorted(p.name for p in (tmp_path / ".claude").iterdir() if p.is_symlink()) == []
    assert (tmp_path / ".claude" / "settings.json").read_text() == "settings.json"


def _wrapped_tools(tmp_path: Path) -> tuple[Path, Path]:
    """rm logs its arguments, and mv first lets another launch finish the same link, as if it had won the race."""
    tools, log = tmp_path / "tools", tmp_path / "rm.log"
    tools.mkdir()
    real_rm, real_mv, real_ln = (shutil.which(tool, path=SYSTEM_PATH) for tool in ("rm", "mv", "ln"))
    (tools / "rm").write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{log}"\nexec {real_rm} "$@"\n')
    (tools / "mv").write_text(
        "#!/bin/sh\n"
        'for last; do :; done\n'
        'src=""; for a; do case $a in -*) ;; *) [ -n "$src" ] || src=$a ;; esac; done\n'
        f'[ -L "$last" ] || {real_ln} -sn -- "$(readlink -- "$src")" "$last"\n'
        f'exec {real_mv} "$@"\n'
    )
    for tool in ("rm", "mv"):
        (tools / tool).chmod(0o755)
    return tools, log


def test_a_launch_that_loses_the_race_never_deletes_the_winners_link(tmp_path):
    claude = _home(tmp_path)
    tools, log = _wrapped_tools(tmp_path)
    account = tmp_path / ".claude-work"
    account.mkdir()
    (account / "settings.json").write_text("written over the link")
    result = _run(tmp_path, "work", path=f"{tools}:{SYSTEM_PATH}")
    assert result.returncode == 0, result.stderr
    removed = log.read_text().split("\n") if log.exists() else []
    assert not any(str(account / name) in line for line in removed for name in ("..odd", ".hidden", "projects", "settings.json"))
    assert sorted(p.name for p in account.iterdir()) == ["..odd", ".hidden", "projects", "settings.json"]
    assert all((account / p.name).resolve() == (claude / p.name).resolve() for p in account.iterdir())


def test_a_launch_mid_rename_survives_another_launchs_cleanup(tmp_path):
    claude = _home(tmp_path)
    (claude / "broken").symlink_to(tmp_path / "nowhere")
    tools = tmp_path / "tools"
    tools.mkdir()
    # Before each rename, a second launch runs from start to finish, cleanup included.
    (tools / "mv").write_text(
        "#!/bin/sh\n"
        f'[ -n "${{NESTED-}}" ] || NESTED=1 {SCRIPT} work >/dev/null || exit 9\n'
        f'exec {shutil.which("mv", path=SYSTEM_PATH)} "$@"\n'
    )
    (tools / "mv").chmod(0o755)
    result = _run(tmp_path, "work", path=f"{tools}:{SYSTEM_PATH}")
    assert result.returncode == 0, result.stderr
    account = tmp_path / ".claude-work"
    assert sorted(p.name for p in account.iterdir()) == ["..odd", ".hidden", "broken", "projects", "settings.json"]
    assert (account / "broken").is_symlink()


def test_keeps_the_link_to_an_entry_that_is_a_broken_symlink(tmp_path):
    claude = _home(tmp_path)
    (claude / "broken").symlink_to(tmp_path / "nowhere")
    _link(tmp_path)
    link = tmp_path / ".claude-work" / "broken"
    os.utime(link, ns=(0, 0), follow_symlinks=False)
    _link(tmp_path)
    assert link.lstat().st_mtime_ns == 0


def test_works_without_a_claude_home(tmp_path):
    _link(tmp_path)
    assert list((tmp_path / ".claude-work").iterdir()) == []
