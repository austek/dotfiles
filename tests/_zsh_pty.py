import os
import pty
import re
import select
import shlex
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OMZ_COMPLETIONS = ROOT / "omz" / ".oh-my-zsh" / "custom" / "completions"
ZSH_COMPLETIONS = ROOT / "zsh" / ".config" / "zsh" / "completions"
ZSH = shutil.which("zsh")
ANSI = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]|\x1b\][^\x07]*\x07|\x07")


def _drain(fd: int, quiet: float) -> str:
    chunks: list[bytes] = []
    while select.select([fd], [], [], quiet)[0]:
        data = os.read(fd, 65536)
        if not data:
            break
        chunks.append(data)
    return ANSI.sub("", b"".join(chunks).decode(errors="replace"))


def tab(home: Path, line: str, *fpath: Path, env: dict[str, str] | None = None) -> str:
    """Types line and a tab into an interactive `zsh -f` whose fpath starts with fpath, and returns the screen text."""
    home.mkdir(parents=True, exist_ok=True)
    shell_env = {"HOME": str(home), "TERM": "dumb", "PATH": "/usr/bin:/bin", **(env or {})}
    master, slave = pty.openpty()
    proc = subprocess.Popen(
        [ZSH or "zsh", "-f"], stdin=slave, stdout=slave, stderr=slave, env=shell_env, cwd=home, close_fds=True
    )
    os.close(slave)
    dirs = " ".join(shlex.quote(str(d)) for d in fpath)
    setup = (
        f"fpath=({dirs} $fpath); autoload -Uz compinit; "
        f"compinit -u -d {shlex.quote(str(home / '.zcompdump'))}; PS1='> '\n"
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
