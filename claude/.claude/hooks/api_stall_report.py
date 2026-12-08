"""Count stalled response streams per day from the Claude Code transcripts and the hook log."""
import json
from collections import Counter
from pathlib import Path
from typing import NamedTuple

MARKER = "The response stopped arriving"


class Stall(NamedTuple):
    day: str
    sidechain: bool
    cause: str


def entries(lines):
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict):
            yield entry


def stalls(lines):
    found = {}
    for entry in entries(line for line in lines if MARKER in line):
        if entry.get("isApiErrorMessage") and MARKER in json.dumps(entry.get("message")):
            found[entry.get("uuid")] = Stall(str(entry.get("timestamp"))[:10], bool(entry.get("isSidechain")),
                                             str(entry.get("streamCutCause") or "unknown"))
    return found


def row(day, main, subagent, cause=""):
    return f"{day:<12}{main:>6}{subagent:>10}  {cause}".rstrip()


def day_row(day, found):
    side = sum(stall.sidechain for stall in found)
    return row(day, len(found) - side, side, ",".join(sorted({stall.cause for stall in found})))


def table(found):
    days = sorted({stall.day for stall in found.values()})
    side = sum(stall.sidechain for stall in found.values())
    body = [day_row(day, [stall for stall in found.values() if stall.day == day]) for day in days]
    return "\n".join([row("day(UTC)", "main", "subagent", "cause"), *body, row("total", len(found) - side, side)])


def connections(lines):
    return dict(Counter(entry.get("connection") or "unknown" for entry in entries(lines)))


def transcript_lines():
    for path in (Path.home() / ".claude" / "projects").rglob("*.jsonl"):
        with path.open(errors="replace") as transcript:
            yield from transcript


def main():
    print(table(stalls(transcript_lines())))
    log = Path.home() / ".local/state/dotfiles/api-stalls.jsonl"
    if log.exists():
        print("\nBy connection, since the hook was installed:")
        for name, count in sorted(connections(log.read_text().splitlines()).items()):
            print(f"{count:>6}  {name}")


if __name__ == "__main__":
    main()
