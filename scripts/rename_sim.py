"""Simulate a release that moves/renames the crashing code of every issue.

Usage: python3 scripts/rename_sim.py tests/fixtures/labelled-sample.txt

File 1 is the labelled sample as-is (release forced to 1.0.0). File 2 is the
same reports with new ids, release 2.0.0, and one code change applied to the
blamed frame of each issue. We count how many labelled issues still map to
their original issue id. Numbers are quoted in DESIGN.md.
"""
from __future__ import annotations

import os
import re
import sys
from collections import defaultdict

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from crashcat.evaluate import read_labels  # noqa: E402
from crashcat.grouping import Tracker  # noqa: E402
from crashcat.parser import Report, parse_file  # noqa: E402
from crashcat.signature import blame_frames  # noqa: E402
from crashcat.store import Store  # noqa: E402


def blocks(path):
    text = open(path, encoding="utf-8").read()
    return [b for b in re.split(r"(?m)^(?==== report )", text) if b.startswith("=== report")]


def mutate(block: str, report: Report, change: str) -> str:
    frames = blame_frames(report)
    if not frames:
        return block
    f = frames[0]
    cls, method = f.cls, f.method
    simple = cls.rsplit(".", 1)[-1]
    pkg = cls.rsplit(".", 1)[0]
    if change == "line shift":
        return re.sub(r":(\d+)\)", lambda m: f":{int(m.group(1)) + 7})", block)
    if change == "package move":
        return block.replace(cls + ".", f"{pkg}.moved.{simple}.")
    if change == "method rename":
        return block.replace(f"{cls}.{method}(", f"{cls}.{method}Impl(")
    if change == "class rename":
        return block.replace(f"{cls}.", f"{cls}V2.").replace(f"({simple}.kt", f"({simple}V2.kt")
    if change == "extract method":
        frame_line = next(l for l in block.splitlines() if f"{cls}.{method}(" in l)
        indent = frame_line[: len(frame_line) - len(frame_line.lstrip())]
        new = f"{indent}at {cls}.{method}Inner({simple}.kt:999)"
        return block.replace(frame_line, new + "\n" + frame_line, 1)
    raise ValueError(change)


def run(path: str, change: str) -> tuple[int, int]:
    truth = read_labels(path)
    raw = blocks(path)
    parsed = {r.id: r for r in parse_file(path) if isinstance(r, Report)}
    week1, week2 = [], []
    for b in raw:
        rid = re.match(r"=== report (\S+) ===", b).group(1)
        b = re.sub(r"(?m)^release: .*$", "release: 1.0.0", b)
        week1.append(b)
        if rid in parsed:
            m = mutate(b, parsed[rid], change)
            m = m.replace(f"=== report {rid} ===", f"=== report {rid}_v2 ===")
            week2.append(re.sub(r"(?m)^release: .*$", "release: 2.0.0", m))
    t = Tracker(Store(":memory:"))
    t.ingest_text("".join(week1))
    t.ingest_text("".join(week2))
    first = defaultdict(set)
    for rid, lab in truth.items():
        r1, r2 = t.store.report(rid), t.store.report(rid + "_v2")
        if r1 and r2:
            first[lab].add(r1["issue_id"] == r2["issue_id"])
    kept = sum(1 for v in first.values() if v == {True})
    return kept, len(first)


def false_merges(path: str) -> tuple[int, int]:
    """Pretend every labelled issue's signature is a newer release of every
    other issue's signature: how many pairs would the rename rule merge?"""
    from dataclasses import replace

    from crashcat.grouping import is_rename

    t = Tracker(Store(":memory:"))
    t.ingest_text(open(path, encoding="utf-8").read())
    truth = read_labels(path)
    sigs: dict[str, object] = {}
    for s in t.store.signatures():
        rid = t.store.db.execute("SELECT id FROM reports WHERE sig_key = ? LIMIT 1", (s.key,)).fetchone()[0]
        sigs[truth[rid]] = s
    pairs = merged = 0
    for a, sa in sigs.items():
        for b, sb in sigs.items():
            if a == b:
                continue
            pairs += 1
            old = replace(sa, min_release="1.0.0", max_release="1.0.0")
            new = replace(sb, min_release="2.0.0", max_release="2.0.0")
            if is_rename(new, old) > 0:
                merged += 1
                print(f"  would merge {b} into {a}")
    return merged, pairs


def main(path: str) -> None:
    for change in ("line shift", "package move", "method rename", "class rename", "extract method"):
        kept, total = run(path, change)
        print(f"{change:<15} {kept:>3} / {total} issues keep their id")
    merged, pairs = false_merges(path)
    print(f"false merges    {merged:>3} / {pairs} ordered pairs of different issues")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "tests/fixtures/labelled-sample.txt")
