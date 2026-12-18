"""Builders for synthetic reports used across the tests."""
from __future__ import annotations

import os

from crashcat.grouping import Tracker
from crashcat.parser import Report, parse_lines
from crashcat.store import Store

FIXTURES = os.path.join(os.path.dirname(__file__), "fixtures")
DATA = os.path.join(os.path.dirname(__file__), "..", "data")
APP = "com.example.notes"


def report_text(
    rid: str,
    trace: str,
    *,
    time: str = "2026-11-02T09:00:00Z",
    release: str = "1.0.0",
    user: str | None = "u_1",
    device: str = "Pixel 8 (Android 15)",
    crashed: str = "yes",
) -> str:
    lines = [f"=== report {rid} ===", f"time: {time}", f"release: {release}"]
    if user is not None:
        lines.append(f"user: {user}")
    lines += [f"device: {device}", f"crashed: {crashed}", "", trace.strip("\n"), ""]
    return "\n".join(lines) + "\n"


def trace(exc: str, *frames: str, causes: list[tuple[str, list[str]]] | None = None) -> str:
    """``trace("java.lang.NPE: msg", "com.x.Foo.bar(Foo.kt:1)", ...)``."""
    out = [exc] + [f"\tat {f}" for f in frames]
    for cause, cframes in causes or []:
        out.append(f"Caused by: {cause}")
        out += [f"\tat {f}" for f in cframes]
    return "\n".join(out)


def parse_one(text: str) -> Report:
    items = list(parse_lines(text.splitlines()))
    assert len(items) == 1, items
    assert isinstance(items[0], Report), items[0]
    return items[0]


def tracker() -> Tracker:
    return Tracker(Store(":memory:"))


def issue_of(t: Tracker, report_id: str) -> str:
    row = t.store.report(report_id)
    assert row is not None, report_id
    return row["issue_id"]
