"""SessionEnd hook: delete the scratchpad of a session that /clear ended."""
import contextlib
import glob
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path


def owned_scratchpad(path, session_id):
    """Return True for a real `claude-<uid>/<project>/<session>/scratchpad` directory of this session."""
    if path.name != "scratchpad" or path.parent.name != session_id or len(path.parents) < 3:
        return False
    root = path.parents[2]
    unlinked = path.resolve() == root.resolve() / path.relative_to(root)
    return root.name == f"claude-{os.getuid()}" and unlinked and path.is_dir()


def in_use(directory):
    """Return True if `/proc` shows a process whose working directory, program or open file is in the directory."""
    target = str(directory.resolve())
    links = (link for pattern in ("cwd", "exe", "fd/*") for link in glob.iglob(f"/proc/[0-9]*/{pattern}"))
    return any(is_inside(link_target(link), target) for link in links)


def link_target(link):
    try:
        return os.readlink(link)
    except OSError:
        return ""


def is_inside(path, directory):
    return path == directory or path.startswith(f"{directory}/")


def deletable(payload):
    if payload.get("reason") != "clear" or not payload.get("scratchpad_dir"):
        return None
    path = Path(payload["scratchpad_dir"])
    return path if owned_scratchpad(path, payload.get("session_id")) and not in_use(path) else None


def delete_detached(path):
    doomed = path.rename(path.with_name(f"scratchpad.deleted-{os.getpid()}"))
    command = [sys.executable, "-I", "-B", __file__, "--delete", str(doomed)]
    subprocess.Popen(command, start_new_session=True, stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def delete_tree(top):
    """Delete the tree, including directories without write permission; symlink targets stay untouched."""
    make_writable(top)
    for parent, names, _ in os.walk(top):
        for name in names:
            make_writable(os.path.join(parent, name))
    shutil.rmtree(top, ignore_errors=True)


def make_writable(directory):
    with contextlib.suppress(OSError):
        if not os.path.islink(directory):
            os.chmod(directory, 0o700)


def handle(text):
    try:
        payload = json.loads(text)
    except ValueError:
        return
    path = deletable(payload) if isinstance(payload, dict) else None
    if path is None:
        return
    try:
        delete_detached(path)
    except OSError as error:
        print(f"clear_scratchpad: not deleted: {error}", file=sys.stderr)


if __name__ == "__main__":
    if sys.argv[1:2] == ["--delete"]:
        delete_tree(sys.argv[2])
    else:
        handle(sys.stdin.read())
