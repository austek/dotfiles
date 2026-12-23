import os
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

FUNCTIONS = Path(__file__).resolve().parent.parent / "zsh" / ".config" / "zsh" / "functions"


def _stub(tmp_path, name, body):
    path = tmp_path / "stubs" / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)


def _line(label, action, name, cwd, target):
    return f"{label}\t{action}\t{name}\t{cwd}\t{target}"


def _stubs(tmp_path, rows, pick="head -n 1", tmux_status=0, running=1):
    table = tmp_path / "rows"
    table.write_text("".join(f"{row}\n" for row in rows))
    helper = f'echo "$*" >>{tmp_path}/helper; [ "$1" = running ] && exit {running}; cat {table}'
    _stub(tmp_path, "cl-helper", helper)
    _stub(tmp_path, "fzf", f'echo "$*" >>{tmp_path}/fzf; {pick}')
    _stub(tmp_path, "tmux", f'echo "$*" >>{tmp_path}/tmux; exit {tmux_status}')


def _run(tmp_path, script, path=None, **env):
    log = shlex.quote(str(tmp_path / "claude"))
    setup = (
        f"fpath=({FUNCTIONS} $fpath); autoload -Uz {FUNCTIONS}/*(:t)\n"
        f'_cl_launch() {{ print -r -- "$PWD|$*" >>{log} }}\n'
    )
    base = {k: v for k, v in os.environ.items() if not k.startswith("TMUX")}
    search = path or f"{tmp_path / 'stubs'}:{os.environ['PATH']}"
    return subprocess.run(
        [shutil.which("zsh"), "-f", "-c", setup + script], cwd=tmp_path, capture_output=True, text=True,
        env={**base, "HOME": str(tmp_path), "WORKSPACE_ROOT": str(tmp_path / "ws"), "PATH": search, **env},
        timeout=20, check=False,
    )


def _log(tmp_path, name):
    path = tmp_path / name
    return path.read_text().splitlines() if path.exists() else []


def _resume_row(tmp_path, name="old-work", target="abc"):
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    return _line("old  old work", "resume", name, str(work), target)


def test_resume_cds_and_starts_a_new_tmux_session(tmp_path):
    _stubs(tmp_path, [_resume_row(tmp_path)])
    result = _run(tmp_path, "cl; pwd")
    assert result.stdout.strip() == str(tmp_path / "work")
    assert _log(tmp_path, "claude") == [f"{tmp_path / 'work'}|--resume abc"]


@pytest.mark.parametrize("flags", ["--burst", "--account team"])
def test_resume_passes_the_account_flag(tmp_path, flags):
    _stubs(tmp_path, [_resume_row(tmp_path)])
    _run(tmp_path, f"cl {flags}")
    assert _log(tmp_path, "claude")[0].endswith(f"|{flags} --resume abc")


def test_land_row_starts_the_skill_in_the_clone(tmp_path):
    _stubs(tmp_path, [_line("PR", "land", "r", str(tmp_path), "https://h/o/r/pull/7")])
    _run(tmp_path, "cl")
    assert _log(tmp_path, "claude") == [f"{tmp_path}|/land-pr-oss https://h/o/r/pull/7"]


def test_missing_folder_is_reported(tmp_path):
    _stubs(tmp_path, [_line("old", "resume", "n", str(tmp_path / "gone"), "abc")])
    result = _run(tmp_path, "cl")
    assert result.returncode == 1
    assert f"no such directory: {tmp_path / 'gone'}" in result.stderr
    assert _log(tmp_path, "claude") == []


def test_row_without_an_action_says_why(tmp_path):
    _stubs(tmp_path, [_line("busy", "none", "n", "/w", "s1")])
    result = _run(tmp_path, "cl")
    assert result.returncode == 1
    assert "outside tmux" in result.stderr


def test_attach_selects_the_pane_on_the_default_server(tmp_path):
    _stubs(tmp_path, [_line("busy", "attach", "n", "/w", "|work:@1.%2")])
    assert _run(tmp_path, "cl", TMUX_TMPDIR=str(tmp_path)).returncode == 0
    socket = f"{tmp_path}/tmux-{os.getuid()}/default"
    assert _log(tmp_path, "tmux") == [
        f"-S {socket} select-window -t work:@1.%2", f"-S {socket} select-pane -t work:@1.%2",
        f"-S {socket} attach-session -t work:@1.%2",
    ]


def test_attach_inside_the_same_server_switches_the_client(tmp_path):
    _stubs(tmp_path, [_line("busy", "attach", "n", "/w", "/s/fh|work:@1.%2")])
    _run(tmp_path, "cl", TMUX="/s/fh,1,0")
    assert _log(tmp_path, "tmux")[-1] == "-S /s/fh switch-client -t work:@1.%2"


def test_attach_to_a_vanished_pane_reports_and_starts_nothing(tmp_path):
    _stubs(tmp_path, [_line("busy", "attach", "n", "/w", "|work:@1.%2")], tmux_status=1)
    result = _run(tmp_path, "cl")
    assert result.returncode == 1
    assert "gone" in result.stderr
    assert len(_log(tmp_path, "tmux")) == 1
    assert _log(tmp_path, "claude") == []


def test_escape_in_fzf_does_nothing(tmp_path):
    _stubs(tmp_path, [_resume_row(tmp_path)], pick="exit 130")
    assert _run(tmp_path, "cl").returncode == 0
    assert _log(tmp_path, "claude") == []


def test_missing_fzf_names_the_package(tmp_path):
    _stubs(tmp_path, [])
    (tmp_path / "stubs" / "fzf").unlink()
    result = _run(tmp_path, "cl", path=str(tmp_path / "stubs"))
    assert result.returncode == 127
    assert "fzf package" in result.stderr


def test_attach_by_unique_name_skips_the_picker(tmp_path):
    _stubs(tmp_path, [_resume_row(tmp_path, "other", "zzz"), _resume_row(tmp_path, "old-work")])
    _run(tmp_path, "cl attach old-work")
    assert _log(tmp_path, "fzf") == []
    assert _log(tmp_path, "claude")[0].endswith("--resume abc")
    assert _log(tmp_path, "helper") == ["rows --running --stopped --all", "running abc"]


def test_attach_by_a_shared_name_opens_the_filtered_picker(tmp_path):
    _stubs(tmp_path, [_resume_row(tmp_path), _resume_row(tmp_path, target="def")])
    _run(tmp_path, "cl attach old-work")
    assert _log(tmp_path, "fzf")[0].endswith("--query old work")


def test_ls_prints_labels_only(tmp_path):
    _stubs(tmp_path, [_resume_row(tmp_path)])
    assert _run(tmp_path, "cl ls").stdout == "old  old work\n"


@pytest.mark.parametrize(("line", "asked"), [
    ("cl ls", "rows --running"),
    ("cl list", "rows --running"),
    ("cl ls --prs", "rows"),
    ("cl list --prs", "rows"),
])
def test_ls_leaves_out_pull_requests_unless_asked(tmp_path, line, asked):
    _stubs(tmp_path, [_resume_row(tmp_path)])
    _run(tmp_path, line)
    assert _log(tmp_path, "helper") == [asked]


def test_find_searches_all_stopped_sessions(tmp_path):
    _stubs(tmp_path, [_resume_row(tmp_path)])
    _run(tmp_path, "cl find old work")
    assert _log(tmp_path, "helper") == ["rows --header enter: open --stopped --all -- old work", "running abc"]


def _new(tmp_path, typed, skill="echo /next-issue", project="echo g/proj", command="cl new --project"):
    (tmp_path / "ws" / "g" / "proj").mkdir(parents=True, exist_ok=True)
    pick = f'case "$*" in *project*) cat >{tmp_path}/offered; {project};; *) {skill};; esac'
    _stubs(tmp_path, [], pick=pick)
    script = f"print -r -- {shlex.quote(typed)} | {command}"
    return _run(tmp_path, script, WORKSPACE_ROOT=str(tmp_path / "ws"), XDG_CONFIG_HOME=str(tmp_path / "config"))


def _started(tmp_path):
    return _log(tmp_path, "claude")


def test_project_picks_project_skill_and_name(tmp_path):
    _new(tmp_path, "fix-x")
    assert _started(tmp_path) == [f"{tmp_path / 'ws/g/proj'}|--name fix-x /next-issue"]
    assert _log(tmp_path, "offered") == ["g/proj"]


def test_none_skill_and_empty_name_pass_neither(tmp_path):
    _new(tmp_path, "", skill="echo none", command="cl new --project --burst")
    assert _started(tmp_path) == [f"{tmp_path / 'ws/g/proj'}|--burst"]


@pytest.mark.parametrize(("command", "args"), [
    ("cl new --project proj", "/next-issue"),
    ("cl new --project=proj", "/next-issue"),
    ("cl --burst new --project proj", "--burst /next-issue"),
    ("cl new --project proj --", "/next-issue"),
])
def test_named_project_skips_the_project_picker(tmp_path, command, args):
    _new(tmp_path, "", command=command)
    assert _log(tmp_path, "offered") == []
    assert _started(tmp_path) == [f"{tmp_path / 'ws/g/proj'}|{args}"]


def test_project_passes_the_session_flags_on(tmp_path):
    _new(tmp_path, "", command="cl new --skills x --project proj --mcps a")
    assert _started(tmp_path) == [f"{tmp_path / 'ws/g/proj'}|--skills x --mcps a /next-issue"]


def test_without_project_new_runs_here(tmp_path):
    _stubs(tmp_path, [])
    _run(tmp_path, "cl new --skills x")
    assert _started(tmp_path) == [f"{tmp_path}|--skills x"]


@pytest.mark.parametrize("command", [
    "cl new proj", "cl new g/proj", "cl --burst new proj --model opus", "cl new --burst proj",
    "cl --account team new proj", "cl new --account=team proj", "cl new --account= team proj",
])
def test_a_first_word_that_names_a_project_starts_nothing(tmp_path, command):
    (tmp_path / "ws" / "g" / "proj").mkdir(parents=True)
    result = _run(tmp_path, command, WORKSPACE_ROOT=str(tmp_path / "ws"))
    assert result.returncode == 2
    assert "cl new --project" in result.stderr
    assert _started(tmp_path) == []


@pytest.mark.parametrize("name", ["a[1]", "x~y", "st*r"])
def test_a_project_name_with_glob_characters_is_still_refused(tmp_path, name):
    (tmp_path / "ws" / "g" / name).mkdir(parents=True)
    result = _run(tmp_path, f"cl new {shlex.quote(name)}", WORKSPACE_ROOT=str(tmp_path / "ws"))
    assert result.returncode == 2
    assert f"cl new --project {name}" in result.stderr
    assert _started(tmp_path) == []


def test_a_glob_word_never_matches_another_project(tmp_path):
    (tmp_path / "ws" / "g" / "proj").mkdir(parents=True)
    result = _run(tmp_path, "cl new 'p*'", WORKSPACE_ROOT=str(tmp_path / "ws"))
    assert result.returncode == 0, result.stderr
    assert _started(tmp_path) == [f"{tmp_path}|p*"]


@pytest.mark.parametrize(("command", "passed"), [
    ("cl new -- proj", "-- proj"),
    ("cl new g", "g"),
    ("cl new proj/x", "proj/x"),
    ("cl new ..", ".."),
    ("cl new nope", "nope"),
    ("cl new --model proj", "--model proj"),
    ("cl new --account proj", "--account proj"),
    ("cl new --account", "--account"),
    ("cl new --burst", "--burst"),
])
def test_a_word_that_names_no_project_reaches_claude(tmp_path, command, passed):
    (tmp_path / "ws" / "g" / "proj").mkdir(parents=True)
    result = _run(tmp_path, command, WORKSPACE_ROOT=str(tmp_path / "ws"))
    assert result.returncode == 0, result.stderr
    assert _started(tmp_path) == [f"{tmp_path}|{passed}"]


def test_skills_file_replaces_the_defaults(tmp_path):
    skills = tmp_path / "config" / "dotfiles" / "cl-skills.txt"
    skills.parent.mkdir(parents=True)
    skills.write_text("\n/mine\n/other\n")
    _new(tmp_path, "", skill="head -n 1")
    assert _started(tmp_path)[0].endswith("|/mine")


@pytest.mark.parametrize("cancelled", [
    {"project": "exit 130"}, {"skill": "exit 130"}, {"command": "true; cl new --project </dev/null"},
])
def test_escape_at_any_prompt_starts_nothing(tmp_path, cancelled):
    result = _new(tmp_path, "x", **cancelled)
    assert result.returncode == 0
    assert _started(tmp_path) == []


def test_unknown_subcommand_is_rejected(tmp_path):
    _stubs(tmp_path, [])
    result = _run(tmp_path, "cl bogus")
    assert result.returncode == 2
    assert "usage" in result.stderr


def _remote_words(tmp_path):
    command = (tmp_path / "remote").read_text()
    zsh, option, inner = shlex.split(command)
    assert (zsh, option) == ("zsh", "-ic")
    return shlex.split(inner)


def _ssh_stub(tmp_path):
    _stub(tmp_path, "ssh", f'echo "$1 $2 $3" >{tmp_path}/ssh; printf %s "$4" >{tmp_path}/remote')


@pytest.mark.parametrize(
    "script",
    ["cl -H box find \"it's here\" 'a b' --burst", "cl find -H box \"it's here\" 'a b' --burst"],
)
def test_host_runs_cl_on_the_server(tmp_path, script):
    _ssh_stub(tmp_path)
    result = _run(tmp_path, script)
    assert result.returncode == 0, result.stderr
    assert _log(tmp_path, "ssh") == ["-t -- box"]
    assert _remote_words(tmp_path) == ["cl", "find", "it's here", "a b", "--burst"]


def test_a_bare_host_opens_the_remote_picker(tmp_path):
    _ssh_stub(tmp_path)
    _run(tmp_path, "cl -H box")
    assert _remote_words(tmp_path) == ["cl"]


def test_host_without_a_name_is_refused(tmp_path):
    _ssh_stub(tmp_path)
    result = _run(tmp_path, "cl -H")
    assert (result.returncode, "needs a host" in result.stderr) == (2, True)
    assert _log(tmp_path, "ssh") == []


def test_host_from_inside_tmux_warns_about_nesting(tmp_path):
    _ssh_stub(tmp_path)
    result = _run(tmp_path, "cl -H box ls", TMUX="/tmp/s,1,0")
    assert "nests" in result.stderr
    assert _remote_words(tmp_path) == ["cl", "ls"]


def test_cl_account_runs_the_account_command(tmp_path):
    _stub(tmp_path, "jq", "exit 0")
    result = _run(tmp_path, '_claude_account_update() { print -r -- "$*" }; cl account update w --label a=b')
    assert (result.stdout, result.stderr) == ("w --label a=b\n", "")


@pytest.mark.parametrize(("reply", "started"), [("y", True), ("n", False), ("", False)])
def test_a_session_that_may_be_running_is_resumed_only_on_yes(tmp_path, reply, started):
    work = tmp_path / "work"
    work.mkdir()
    _stubs(tmp_path, [_line("old  old work", "ask", "old-work", str(work), "abc")])
    result = _run(tmp_path, f"print -r -- {shlex.quote(reply)} | cl")
    assert "may be running" in result.stderr
    assert _log(tmp_path, "claude") == ([f"{work}|--resume abc"] if started else [])


def test_a_session_started_while_the_picker_was_open_is_not_resumed_again(tmp_path):
    _stubs(tmp_path, [_resume_row(tmp_path)], running=0)
    result = _run(tmp_path, "cl")
    assert result.returncode == 1
    assert "is running now" in result.stderr
    assert _log(tmp_path, "helper")[-1] == "running abc"
    assert _log(tmp_path, "claude") == []


@pytest.mark.skipif(shutil.which("tmux") is None, reason="tmux not installed")
@pytest.mark.parametrize(
    ("recorded", "account", "found"),
    [("work", "work", True), ("work-dev", "work", False), ("team-with-idea-77", "team", False),
     ("team-with-idea-77", "team-with-idea-77", True), ("dev-plugins-x", "dev-plugins-x", True)],
)
def test_a_session_is_found_by_its_recorded_account_without_an_environment_record(tmp_path, recorded, account, found):
    with tempfile.TemporaryDirectory(prefix="cl") as sockets:
        env = {"TMUX_TMPDIR": sockets, "DOTFILES_CLAUDE_ACCOUNT": ""}
        script = (
            "unset DOTFILES_CLAUDE_ACCOUNT; tmux -f /dev/null new-session -d -s proj-x sleep 30\n"
            f"tmux set-option -t '=proj-x:' @claude_account {recorded}\n"
            f"_claude_account_has_session {account}; print $?; tmux kill-server"
        )
        result = _run(tmp_path, script, **env)
    assert result.stdout.strip() == ("0" if found else "1"), result.stderr


@pytest.mark.parametrize(("reply", "started"), [("y", True), ("n", False)])
def test_a_resume_asks_when_the_recheck_cannot_tell(tmp_path, reply, started):
    _stubs(tmp_path, [_resume_row(tmp_path)], running=2)
    result = _run(tmp_path, f"print -r -- {reply} | cl")
    assert "may be running" in result.stderr
    assert bool(_log(tmp_path, "claude")) is started


def test_a_failing_helper_opens_no_picker(tmp_path):
    _stubs(tmp_path, [])
    _stub(tmp_path, "cl-helper", "exit 3")
    assert _run(tmp_path, "cl").returncode == 3
    assert _log(tmp_path, "fzf") == []


def test_project_without_any_project_says_so(tmp_path):
    _stubs(tmp_path, [])
    result = _run(tmp_path, "cl new --project", WORKSPACE_ROOT=str(tmp_path / "empty"))
    assert result.returncode == 1
    assert "no project" in result.stderr
    assert _log(tmp_path, "fzf") == []


def test_remote_quoting_ignores_the_rcquotes_option(tmp_path):
    _ssh_stub(tmp_path)
    _run(tmp_path, "setopt rcquotes; cl -H box find \"it's; touch pwned\"")
    assert _remote_words(tmp_path) == ["cl", "find", "it's; touch pwned"]


def test_an_empty_host_is_refused(tmp_path):
    _ssh_stub(tmp_path)
    result = _run(tmp_path, "cl -H '' ls")
    assert result.returncode == 2
    assert "needs a host" in result.stderr


def test_a_row_without_a_name_is_not_matched_by_its_folder(tmp_path):
    row = _resume_row(tmp_path, name="")
    _stubs(tmp_path, [row])
    _run(tmp_path, f"cl attach {shlex.quote(str(tmp_path / 'work'))}")
    assert _log(tmp_path, "fzf") != []


@pytest.mark.parametrize("flags", ["--burst", "--account team", "--account=team --burst"])
def test_account_flags_before_the_account_command_are_ignored(tmp_path, flags):
    _stub(tmp_path, "jq", "exit 0")
    result = _run(tmp_path, f'_claude_account_ls() {{ print -r -- listed }}; cl {flags} account ls')
    assert (result.stdout, result.stderr) == ("listed\n", "")


def test_project_with_a_named_project_and_no_fzf_names_the_package(tmp_path):
    (tmp_path / "ws" / "g" / "proj").mkdir(parents=True)
    _stubs(tmp_path, [])
    (tmp_path / "stubs" / "fzf").unlink()
    result = _run(tmp_path, "cl new --project proj", path=str(tmp_path / "stubs"), WORKSPACE_ROOT=str(tmp_path / "ws"))
    assert result.returncode == 127
    assert "fzf package" in result.stderr
    assert "command not found" not in result.stderr


def test_a_warning_row_is_a_header_that_cannot_be_picked(tmp_path):
    warning = _line("WARN no list", "warn", "", "", "")
    _stubs(tmp_path, [warning, _resume_row(tmp_path)], pick="tail -n 1")
    _run(tmp_path, "cl")
    assert "--header-lines=1" in _log(tmp_path, "fzf")[0]


@pytest.mark.parametrize(("command", "passed"), [
    ("cl new", ""),
    ("cl new -H box --resume abc", "-H box --resume abc"),
    ("cl new account -- --burst", "account -- --burst"),
    ("cl --burst new hi", "--burst hi"),
    ("cl new hi --account team", "hi --account team"),
    ("cl --burst new a -- --burst b", "--burst a -- --burst b"),
    ("cl --account team new -H x", "--account team -H x"),
    ("cl --account=team --burst new", "--account=team --burst"),
    ("cl --account= team new hi", "--account= team hi"),
])
def test_new_hands_its_arguments_to_the_launcher(tmp_path, command, passed):
    result = _run(tmp_path, command)
    assert result.returncode == 0, result.stderr
    assert _log(tmp_path, "claude") == [f"{tmp_path}|{passed}"]


def test_an_empty_account_flag_does_not_take_a_claude_argument_as_its_name(tmp_path):
    result = _run(tmp_path, "cl --account= new hi")
    assert (result.returncode, _log(tmp_path, "claude")) == (2, [])


def test_claude_is_not_shadowed_by_a_function(tmp_path):
    assert _run(tmp_path, "print -r -- ${+functions[claude]}").stdout.strip() == "0"


@pytest.mark.parametrize(("command", "only", "prs_hint"), [
    ("cl", "", ""),
    ("cl attach", " --running", "  ctrl-p PRs"),
])
def test_the_picker_lists_top_down_and_switches_views_with_keys(tmp_path, command, only, prs_hint):
    _stubs(tmp_path, [_resume_row(tmp_path)])
    _run(tmp_path, command)
    fzf = _log(tmp_path, "fzf")[0]
    hint = f"ctrl-r active  ctrl-f finished  ctrl-a all{prs_hint}"
    assert (f"ctrl-p:reload(cl-helper rows --header '{hint}')" in fzf) == bool(prs_hint)
    assert "--layout=reverse" in fzf
    assert "--header-lines=1" in fzf
    for key, flags in [("ctrl-r", only), ("ctrl-f", " --stopped --all"), ("ctrl-a", f"{only} --with-stopped --all")]:
        assert f"{key}:reload(cl-helper rows --header '{hint}'{flags})" in fzf
    assert _log(tmp_path, "helper")[0] == f"rows --header {hint}{only}"


def test_a_search_has_no_view_keys(tmp_path):
    _stubs(tmp_path, [_resume_row(tmp_path)])
    _run(tmp_path, "cl find old")
    assert "--bind" not in _log(tmp_path, "fzf")[0]


def test_enter_on_an_empty_list_is_not_an_error(tmp_path):
    _stubs(tmp_path, [], pick="exit 1")
    assert _run(tmp_path, "cl").returncode == 0


def test_list_is_the_same_as_ls(tmp_path):
    _stubs(tmp_path, [_resume_row(tmp_path)])
    assert _run(tmp_path, "cl list").stdout == "old  old work\n"


@pytest.mark.parametrize("args", ["--model opus", "--name 'my fix'", "-- 'fix it'"])
def test_claude_arguments_skip_the_skill_and_name_prompts(tmp_path, args):
    result = _new(tmp_path, "typed", command=f"cl new --project proj {args}")
    assert _log(tmp_path, "fzf") == []
    assert "name (" not in result.stderr
    assert len(_started(tmp_path)) == 1
    assert not _started(tmp_path)[0].endswith("/next-issue")


def test_a_bare_project_never_takes_an_option_as_its_query(tmp_path):
    _new(tmp_path, "", command="cl new --project --model opus")
    assert _log(tmp_path, "offered") == ["g/proj"]
    assert _started(tmp_path) == [f"{tmp_path / 'ws/g/proj'}|--model opus"]


def test_an_empty_project_query_opens_the_picker(tmp_path):
    _new(tmp_path, "", command="cl new --project=")
    assert _log(tmp_path, "offered") == ["g/proj"]
    assert _started(tmp_path) == [f"{tmp_path / 'ws/g/proj'}|/next-issue"]


def test_an_empty_project_query_takes_the_next_word(tmp_path):
    _new(tmp_path, "", command="cl new --project= proj")
    assert _log(tmp_path, "offered") == []
    assert _started(tmp_path) == [f"{tmp_path / 'ws/g/proj'}|/next-issue"]


def test_a_bare_project_before_a_double_dash_keeps_the_prompt(tmp_path):
    _new(tmp_path, "", command="cl new --project -- 'fix it'")
    assert _log(tmp_path, "offered") == ["g/proj"]
    assert _started(tmp_path) == [f"{tmp_path / 'ws/g/proj'}|-- fix it"]


def test_help_wins_over_a_bare_project_query(tmp_path):
    _stubs(tmp_path, [])
    result = _run(tmp_path, "cl new --project -h")
    assert result.returncode == 0
    assert "--project" in result.stdout
    assert _started(tmp_path) == []


def test_start_is_no_longer_a_command(tmp_path):
    _stubs(tmp_path, [])
    result = _run(tmp_path, "cl start")
    assert result.returncode == 2
    assert "usage" in result.stderr
    assert _started(tmp_path) == []


@pytest.mark.parametrize("line", ["cl help", "cl --help", "cl -h", "cl --burst help"])
def test_help_lists_the_commands_and_starts_nothing(tmp_path, line):
    _stubs(tmp_path, [])
    result = _run(tmp_path, line)
    assert result.returncode == 0
    assert all(command in result.stdout for command in ("ls, list", "attach", "find", "new", "account", "help"))
    assert not any(line.lstrip().startswith("start ") for line in result.stdout.splitlines())
    assert (_log(tmp_path, "claude"), _log(tmp_path, "helper")) == ([], [])


@pytest.mark.parametrize(("line", "usage"), [
    ("cl ls --help", "Usage: cl ls"),
    ("cl list -h", "Usage: cl ls"),
    ("cl attach --help", "attach [<name>]"),
    ("cl attach work -h", "attach [<name>]"),
    ("cl find old --help", "find [<word>...]"),
    ("cl help find", "find [<word>...]"),
    ("cl --help attach", "attach [<name>]"),
    ("cl help help", "Usage: cl help"),
    ("cl new --help", "new [<flag>...]"),
    ("cl --burst new --skills x -h", "new [<flag>...]"),
    ("cl help new", "new [<flag>...]"),
    ("cl account --help", "Usage: cl account <command>"),
    ("cl account help", "Usage: cl account <command>"),
    ("cl help account", "Usage: cl account <command>"),
    ("cl account create --help", "Usage: cl account create"),
    ("cl account update work -h", "Usage: cl account update"),
    ("cl account rename a b --help", "Usage: cl account rename"),
    ("cl account remove x --help", "Usage: cl account remove"),
    ("cl account ls --help", "Usage: cl account ls"),
    ("cl account help remove", "Usage: cl account remove"),
    ("cl help account create", "Usage: cl account create"),
    ("cl help -h", "Usage: cl [-H <host>]"),
    ("cl account help --help", "Usage: cl account <command>"),
    ("cl account help remove -h", "Usage: cl account remove"),
])
def test_every_command_prints_its_own_help_and_runs_nothing(tmp_path, line, usage):
    _stubs(tmp_path, [_resume_row(tmp_path)])
    result = _run(tmp_path, f"_claude_account_ls() {{ print ran }}; {line}")
    assert (result.returncode, result.stderr) == (0, "")
    assert usage in result.stdout.splitlines()[0]
    assert "ran" not in result.stdout.split()
    assert (_log(tmp_path, "claude"), _log(tmp_path, "helper"), _log(tmp_path, "fzf")) == ([], [], [])


def test_new_help_lists_every_flag(tmp_path):
    result = _run(tmp_path, "cl new --help")
    assert all(flag in result.stdout for flag in ("--project", "--account", "--burst", "--mcps", "--plugins", "--skills"))


def test_account_create_and_update_help_list_the_options(tmp_path):
    for sub in ("create", "update"):
        result = _run(tmp_path, f"cl account {sub} --help")
        assert all(o in result.stdout for o in ("--telemetry", "--label", "--unset-label", "--api-key-env", "--no-api-key"))


@pytest.mark.parametrize("line", ["cl help nope", "cl help account nope", "cl account help options"])
def test_help_for_an_unknown_command_fails(tmp_path, line):
    result = _run(tmp_path, line)
    assert result.returncode == 2
    assert result.stdout == ""
    assert "no " in result.stderr


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_help_after_a_literal_double_dash_reaches_claude(tmp_path, flag):
    _run(tmp_path, f"cl new -- {flag}")
    assert _log(tmp_path, "claude") == [f"{tmp_path}|-- {flag}"]
