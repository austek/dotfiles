import os
import pty
import re
import select
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
COMPLETIONS = ROOT / "zsh" / ".config" / "zsh" / "completions"
ANSI = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]|\x1b\][^\x07]*\x07|\x07")

ZSH = shutil.which("zsh")

pytestmark = pytest.mark.skipif(ZSH is None, reason="zsh not installed")


def _drain(fd: int, quiet: float) -> str:
    chunks: list[bytes] = []
    while select.select([fd], [], [], quiet)[0]:
        data = os.read(fd, 65536)
        if not data:
            break
        chunks.append(data)
    return ANSI.sub("", b"".join(chunks).decode(errors="replace"))


def tab(tmp_path: Path, line: str) -> str:
    home = tmp_path / "home"
    home.mkdir()
    env = {"HOME": str(home), "TERM": "dumb", "PATH": "/usr/bin:/bin"}
    master, slave = pty.openpty()
    proc = subprocess.Popen(
        [ZSH or "zsh", "-f"], stdin=slave, stdout=slave, stderr=slave, env=env, cwd=home, close_fds=True
    )
    os.close(slave)
    setup = (
        f"fpath=({shlex.quote(str(COMPLETIONS))} $fpath); autoload -Uz compinit; "
        f"compinit -u -d {shlex.quote(str(tmp_path / 'zcompdump'))}; PS1='> '\n"
    )
    try:
        os.write(master, setup.encode())
        _drain(master, 2.0)
        os.write(master, f"{line}\t".encode())
        return _drain(master, 3.0)
    finally:
        proc.kill()
        proc.wait()
        os.close(master)


@pytest.mark.parametrize(
    ("line", "options"),
    [
        ("dfctl overlay forget --", ("--dry-run", "--verbose", "--help")),
        ("dfctl overlay clone --", ("--repo", "--dest", "--dry-run")),
        ("dfctl foothold stop --", ("--dry-run", "--verbose", "--help")),
    ],
)
def test_subcommand_options_are_offered(tmp_path, line, options):
    out = tab(tmp_path, line)
    assert all(option in out for option in options), out


@pytest.mark.parametrize("action", ["start", "stop", "restart"])
def test_foothold_accounts_are_offered(tmp_path, action):
    out = tab(tmp_path, f"dfctl foothold {action} ")
    assert all(account in out for account in ("all", "main", "burst")), out


def test_foothold_account_completes_from_a_prefix(tmp_path):
    assert "dfctl foothold restart burst" in tab(tmp_path, "dfctl foothold restart b")
