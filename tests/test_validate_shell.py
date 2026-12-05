import shutil
import subprocess
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "validate-shell.sh"
_BROKEN = "#!/bin/bash\necho $1\n"
_CLEAN = '#!/bin/bash\necho "$1"\n'

pytestmark = pytest.mark.skipif(shutil.which("shellcheck") is None, reason="shellcheck is not installed")


def _lint(root, scripts, mode=0o755):
    for relative, content in scripts.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content)
        path.chmod(mode)
    return subprocess.run(["bash", str(_SCRIPT)], cwd=root, capture_output=True, text=True, check=False)


@pytest.mark.parametrize("name", ["broken.sh", "broken-hook"])
def test_scripts_in_nested_worktrees_are_not_linted(tmp_path, name):
    result = _lint(tmp_path, {"ok.sh": _CLEAN, f".claude/worktrees/other/{name}": _BROKEN})

    assert result.returncode == 0, result.stdout


@pytest.mark.parametrize(("name", "mode"), [("broken.sh", 0o644), ("broken-hook", 0o755)])
def test_other_scripts_under_claude_are_still_linted(tmp_path, name, mode):
    result = _lint(tmp_path, {f".claude/hooks/{name}": _BROKEN}, mode)

    assert result.returncode == 1
