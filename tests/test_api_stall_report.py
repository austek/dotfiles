import json

from hook_support import load_hook

report = load_hook("api_stall_report.py")
MARKER = "API Error: The response stopped arriving. The response above may be incomplete."


def failure(uuid, side=False, day="2026-12-01", flagged=True):
    return json.dumps({"uuid": uuid, "isSidechain": side, "timestamp": f"{day}T10:00:00Z",
                       "isApiErrorMessage": flagged, "streamCutCause": "watchdog",
                       "message": {"content": [{"type": "text", "text": MARKER}]}})


def test_duplicates_count_once_and_quotes_are_ignored():
    lines = [failure("a"), failure("a"), failure("q", flagged=False), "{bad " + MARKER]
    assert list(report.stalls(lines)) == ["a"]


def test_table_separates_main_and_subagent():
    found = report.stalls([failure("a"), failure("b", side=True), failure("c", side=True)])
    rows = report.table(found).splitlines()
    assert rows[0].split() == ["day(UTC)", "main", "subagent", "cause"]
    assert rows[1].split() == ["2026-12-01", "1", "2", "watchdog"]
    assert rows[-1].split() == ["total", "1", "2"]


def test_connections_counts_the_hook_log():
    lines = [json.dumps({"connection": "home"}), json.dumps({"connection": "home"}),
             json.dumps({"connection": None}), "{bad"]
    assert report.connections(lines) == {"home": 2, "unknown": 1}
