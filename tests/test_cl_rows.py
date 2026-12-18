import pytest
from cl_rows import Pane, running_rows, stopped_rows
from claude_session_find import Session


def _agent(pid, status, name="dengjen mod 2", sid="s1", started=1):
    return {"pid": pid, "status": status, "name": name, "cwd": "/w/d", "sessionId": sid, "startedAt": started}


PANES = [Pane("", "d:@1.%1", 10)]
PARENT = {11: 10, 10: 1}.get


@pytest.mark.parametrize("status,rank", [("waiting", 0), ("idle", 1), ("busy", 4), ("shell", 4)])
def test_status_sets_rank(status, rank):
    assert running_rows([_agent(11, status)], PANES, PARENT)[0].rank == rank


def test_row_attaches_to_the_pane_of_an_ancestor_pid():
    row = running_rows([_agent(11, "idle")], PANES, PARENT)[0]
    assert (row.action, row.name, row.target) == ("attach", "dengjen-mod-2", "|d:@1.%1")


def test_session_outside_tmux_is_not_resumable():
    assert running_rows([_agent(99, "idle")], PANES, lambda _: 1)[0].action == "none"


def test_repeated_names_get_a_suffix_by_start_time():
    agents = [_agent(11, "idle", sid="b", started=2), _agent(11, "idle", sid="a", started=1)]
    rows = running_rows(agents, PANES, PARENT)
    assert [r.name for r in rows] == ["dengjen-mod-2-2", "dengjen-mod-2"]


def test_odd_characters_keep_one_line_of_five_fields():
    line = running_rows([_agent(11, "idle", name='a\tb\nc.d:e"')], PANES, PARENT)[0].line()
    assert "\n" not in line
    assert len(line.split("\t")) == 5


def test_running_sessions_are_not_listed_as_stopped():
    sessions = [Session("s1", "t", "/w/d", "main", (), (), 2.0), Session("s2", "u", "/w/d", "main", (), (), 1.0)]
    assert [(r.action, r.target) for r in stopped_rows(sessions, {"s1"})] == [("resume", "s2")]


def test_stopped_sessions_are_newest_first_and_limited():
    sessions = [Session(str(n), "t", "/w/d", "", (), (), float(n)) for n in range(5)]
    assert [r.target for r in stopped_rows(sessions, set(), limit=2)] == ["4", "3"]
