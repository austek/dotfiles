import json
import os
import subprocess
from pathlib import Path

import claude_session_find as csf

SCRIPT = Path(__file__).resolve().parent.parent / "bin" / "claude-session-find"


def _write(root, project, session_id, records, mtime=None):
    path = root / project / f"{session_id}.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) if isinstance(r, dict) else r for r in records) + "\n")
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def _user(text, cwd="/work/repo", branch="main", **extra):
    return {"type": "user", "cwd": cwd, "gitBranch": branch, "message": {"role": "user", "content": text}, **extra}


def _search(root, *keywords, limit=20):
    return csf.search(root, keywords, limit)


def test_custom_title_beats_ai_title_and_first_prompt(tmp_path):
    _write(tmp_path, "p", "s1", [_user("first prompt"), {"type": "ai-title", "aiTitle": "AI"},
                                 {"type": "custom-title", "customTitle": "Mine"}])
    assert _search(tmp_path)[0].title == "Mine"


def test_title_falls_back_to_ai_title_then_first_prompt(tmp_path):
    _write(tmp_path, "p", "a", [_user("hello"), {"type": "ai-title", "aiTitle": "AI"}])
    _write(tmp_path, "p", "b", [_user("only prompt")])
    titles = {s.id: s.title for s in _search(tmp_path)}
    assert titles == {"a": "AI", "b": "only prompt"}


def test_keywords_all_must_match_across_title_branch_pr_and_prompts(tmp_path):
    records = [_user("migrate the jobs ui", branch="feature/DEV-1_jobs"),
               {"type": "pr-link", "prUrl": "https://github.com/o/r/pull/9"},
               {"type": "custom-title", "customTitle": "Jobs"}]
    _write(tmp_path, "p", "s1", records)
    assert [s.id for s in _search(tmp_path, "JOBS", "dev-1", "pull/9", "migrate")] == ["s1"]
    assert _search(tmp_path, "jobs", "absent") == []


def test_content_blocks_count_but_tool_results_sidechains_and_meta_do_not(tmp_path):
    blocks = _user([{"type": "text", "text": "typed words"}, {"type": "tool_result", "content": "secretoutput"}])
    noise = [_user("sidechainword", isSidechain=True), _user("metaword", isMeta=True)]
    _write(tmp_path, "p", "s1", [blocks, *noise])
    assert _search(tmp_path, "typed")
    assert not any(_search(tmp_path, word) for word in ("secretoutput", "sidechainword", "metaword"))


def test_typed_text_beside_a_tool_result_counts_in_a_later_record(tmp_path):
    blocks = _user([{"type": "text", "text": "typed words"}, {"type": "tool_result", "content": "secretoutput"}])
    _write(tmp_path, "p", "s1", [_user("first"), blocks])
    assert _search(tmp_path, "typed")
    assert not _search(tmp_path, "secretoutput")


def test_meta_and_sidechain_records_supply_no_directory_or_branch(tmp_path):
    noise = [_user("m", cwd="/meta/dir", branch="meta-branch", isMeta=True),
             _user("s", cwd="/side/dir", branch="side-branch", isSidechain=True)]
    _write(tmp_path, "p", "s1", [*noise, _user("real", cwd="/real/dir", branch="real-branch")])
    session = _search(tmp_path)[0]
    assert (session.cwd, session.branch) == ("/real/dir", "real-branch")
    assert _search(tmp_path, "meta-branch") == []


def test_sessions_without_a_directory_are_skipped(tmp_path):
    _write(tmp_path, "p", "s1", [{"type": "ai-title", "aiTitle": "No cwd"}])
    assert _search(tmp_path) == []


def test_malformed_lines_are_skipped(tmp_path):
    _write(tmp_path, "p", "s1", ["{not json", "[1, 2]", json.dumps(_user("kept"))])
    assert [s.title for s in _search(tmp_path)] == ["kept"]


def test_results_are_newest_first_and_limited(tmp_path):
    for index, name in enumerate(("old", "mid", "new")):
        _write(tmp_path, "p", name, [_user(name)], mtime=1_000_000 + index)
    assert [s.id for s in _search(tmp_path, limit=2)] == ["new", "mid"]


def test_resume_command_quotes_the_directory(tmp_path):
    _write(tmp_path, "p", "abc", [_user("x", cwd="/work/it's here")])
    command = _search(tmp_path)[0].resume_command()
    assert command == "cd '/work/it'\"'\"'s here' && claude --resume abc"


def test_cli_prints_title_branch_and_resume_command(tmp_path):
    _write(tmp_path, "p", "abc", [_user("fix pane", branch="fix/x")])
    result = subprocess.run([str(SCRIPT), "--root", str(tmp_path), "pane"], capture_output=True, text=True, check=False, timeout=30)
    assert result.returncode == 0
    assert "fix pane  [fix/x]" in result.stdout
    assert f"cd /work/repo && CLAUDE_CONFIG_DIR={tmp_path.parent} claude --resume abc" in result.stdout


def test_default_root_resume_command_sets_no_config_dir(tmp_path):
    _write(tmp_path, "p", "abc", [_user("x")])
    session = _search(tmp_path)[0]
    assert csf.format_session(session, csf.DEFAULT_ROOT).endswith("cd /work/repo && claude --resume abc")


def test_cli_exits_1_without_a_match_and_2_without_a_root(tmp_path):
    _write(tmp_path, "p", "abc", [_user("hello")])
    none = subprocess.run([str(SCRIPT), "--root", str(tmp_path), "zzz"], capture_output=True, text=True, check=False, timeout=30)
    missing = subprocess.run([str(SCRIPT), "--root", str(tmp_path / "nope")], capture_output=True, text=True, check=False, timeout=30)
    assert (none.returncode, missing.returncode) == (1, 2)
    assert "no such directory" in missing.stderr


def test_a_session_copied_to_a_second_project_is_listed_once_from_the_matching_dir(tmp_path):
    _write(tmp_path, "-work-repo", "s1", [_user("new", cwd="/work/repo")], mtime=1)
    _write(tmp_path, "-work-old", "s1", [_user("old", cwd="/work/repo")], mtime=2)
    found = _search(tmp_path)
    assert [(s.id, s.prompts) for s in found] == [("s1", ("new",))]
