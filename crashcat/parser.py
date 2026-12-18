"""Turn a weekly report file into validated, structured reports.

The parser never raises on bad input. Every block that starts with a
``=== report ... ===`` line becomes either a :class:`Report` or an
:class:`InvalidBlock` carrying the reason it was rejected.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Iterable, Iterator

HEADER_RE = re.compile(r"^\s*===\s*report\b(.*?)===\s*$", re.IGNORECASE)
FIELD_RE = re.compile(r"^([A-Za-z_][A-Za-z_ ]*?)\s*:\s*(.*)$")
FRAME_RE = re.compile(r"^(\s*)at\s+([^\s(]+)\s*(?:\((.*)\))?\s*$")
MORE_RE = re.compile(r"^\s*\.\.\.\s*\d+\s+more\s*$")
# A throwable line: optional "Caused by:" / "Suppressed:" prefix, then a
# dotted (or at least capitalised) type name, then an optional message.
THROWABLE_RE = re.compile(
    r"^(\s*)(?:(Caused by|Suppressed):\s*)?"
    r"((?:[A-Za-z_$][\w$]*\.)*[A-Za-z_$][\w$]*)"
    r"(?::\s?(.*))?\s*$"
)
REQUIRED_FIELDS = ("time", "release", "device", "crashed")
YES = {"yes", "true", "y", "1"}
NO = {"no", "false", "n", "0"}


@dataclass(frozen=True)
class Frame:
    """One ``at pkg.Class.method(File.kt:12)`` line."""

    symbol: str          # pkg.Class.method
    file: str | None     # File.kt, or None for "Native Method"/"Unknown Source"
    line: int | None

    @property
    def cls(self) -> str:
        return self.symbol.rsplit(".", 1)[0] if "." in self.symbol else self.symbol

    @property
    def method(self) -> str:
        return self.symbol.rsplit(".", 1)[-1]

    def __str__(self) -> str:
        loc = self.file or "Unknown Source"
        if self.file and self.line is not None:
            loc = f"{self.file}:{self.line}"
        return f"{self.symbol}({loc})"


@dataclass
class Throwable:
    """One exception in a cause chain."""

    type: str
    message: str
    frames: list[Frame] = field(default_factory=list)

    @property
    def simple_type(self) -> str:
        return self.type.rsplit(".", 1)[-1]


@dataclass
class Report:
    id: str
    time: datetime
    release: str
    user: str | None
    device: str
    crashed: bool
    chain: list[Throwable]   # outermost first, root cause last
    raw_trace: str

    @property
    def root(self) -> Throwable:
        return self.chain[-1]


@dataclass
class InvalidBlock:
    id: str | None
    reason: str


def split_blocks(lines: Iterable[str]) -> Iterator[tuple[str | None, list[str]]]:
    """Yield ``(header_id, body_lines)`` for each report header.

    Text before the first header is ignored. A header with no ID yields
    ``None`` (or an empty string) so the caller can count it as invalid.
    """
    current_id: str | None = None
    body: list[str] = []
    started = False
    for raw in lines:
        line = raw.rstrip("\r\n")
        m = HEADER_RE.match(line)
        if m:
            if started:
                yield current_id, body
            started = True
            current_id = m.group(1).strip()
            body = []
        elif started:
            body.append(line)
    if started:
        yield current_id, body


def parse_time(value: str) -> datetime | None:
    """ISO-8601 (with or without zone, date-only allowed) or Unix epoch
    seconds/milliseconds. Anything else -- "yesterday", a truncated
    "2026-11-0" -- is not a time."""
    value = value.strip()
    if not value:
        return None
    if re.fullmatch(r"\d{10}(\d{3})?", value):
        secs = int(value) / (1000 if len(value) == 13 else 1)
        return datetime.fromtimestamp(secs, tz=timezone.utc)
    if not re.match(r"^\d{4}-\d{2}-\d{2}", value):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00").replace("z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


MISSING_USER = {"", "-", "null", "none", "nil", "unknown", "n/a", "anonymous"}
# Extra frame syntaxes, so traces from non-JVM apps are still understood:
#   Dart/Flutter: "#0      Foo.bar (package:app/foo.dart:12:5)"
#   iOS/macOS:    "3   MyApp    0x0000000102a4 -[Foo bar:] + 120"
#   Python:       'File "app/foo.py", line 12, in bar'
DART_FRAME_RE = re.compile(r"^\s*#\d+\s+(\S.*?)\s+\((.*)\)\s*$")
APPLE_FRAME_RE = re.compile(r"^\s*\d+\s+(\S+)\s+0x[0-9a-fA-F]+\s+(.+?)(?:\s+\+\s+\d+)?\s*$")
PY_FRAME_RE = re.compile(r'^\s*File "([^"]+)", line (\d+), in (\S+)\s*$')


def _other_frame(line: str) -> Frame | None:
    m = DART_FRAME_RE.match(line)
    if m:
        loc = m.group(2)
        parts = loc.rsplit(":", 2)
        lineno = int(parts[1]) if len(parts) == 3 and parts[1].isdigit() else None
        return Frame(m.group(1), parts[0] if len(parts) == 3 else loc, lineno)
    m = APPLE_FRAME_RE.match(line)
    if m:
        return Frame(f"{m.group(1)}.{m.group(2)}", None, None)
    m = PY_FRAME_RE.match(line)
    if m:
        module = re.sub(r"\.py$", "", m.group(1)).replace("/", ".").lstrip(".")
        return Frame(f"{module}.{m.group(3)}", m.group(1), int(m.group(2)))
    return None


def parse_trace(lines: list[str]) -> list[Throwable]:
    """Parse a JVM-style stack trace into a cause chain.

    ``Suppressed:`` blocks (and anything nested inside them) are skipped:
    they describe secondary failures, not the one that was thrown.
    Lines that are neither frames nor throwable headers are treated as
    continuations of the current message (e.g. an HTTP body on a new line).
    """
    chain: list[Throwable] = []
    suppressed_indent: int | None = None
    for line in lines:
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        stripped = line.strip()
        if suppressed_indent is not None:
            # A suppressed block owns every following line indented at least
            # as deep as its header (its frames, its own causes, "... N more").
            # The main chain resumes with a shallower line, normally the next
            # "Caused by:".
            if indent > suppressed_indent or (
                indent == suppressed_indent
                and not (suppressed_indent == 0 and stripped.startswith("Caused by:"))
            ):
                continue
            suppressed_indent = None

        frame = _jvm_frame(line) or _other_frame(line)
        if frame is not None:
            if not chain:
                chain.append(Throwable("UnknownError", ""))
            chain[-1].frames.append(frame)
            continue
        if MORE_RE.match(line):
            continue
        tm = THROWABLE_RE.match(line)
        if tm and _looks_like_throwable(tm.group(3), tm.group(2), not chain):
            if tm.group(2) == "Suppressed":
                suppressed_indent = indent
                continue
            chain.append(Throwable(tm.group(3), (tm.group(4) or "").strip()))
            continue
        if not chain:
            chain.append(_throwable_from_free_text(stripped))
            continue
        if chain[-1].frames:
            # Text after frames that is not a cause: ignore (log noise).
            continue
        # Continuation of a multi-line message (e.g. an HTTP body).
        sep = "\n" if chain[-1].message else ""
        chain[-1].message += sep + stripped
    return chain


def _jvm_frame(line: str) -> Frame | None:
    fm = FRAME_RE.match(line)
    if not fm:
        return None
    symbol = fm.group(2).strip()
    loc = (fm.group(3) or "").strip()
    file, lineno = None, None
    if loc and loc not in ("Native Method", "Unknown Source"):
        if ":" in loc:
            file, _, num = loc.rpartition(":")
            num = num.split(":")[0]
            lineno = int(num) if num.isdigit() else None
        else:
            file = loc
    return Frame(symbol, file, lineno)


def _throwable_from_free_text(text: str) -> Throwable:
    """First trace line that is not a plain "pkg.Type: message", e.g.
    "Fatal Exception: java.lang.IllegalStateException: boom"."""
    m = re.search(r"((?:[A-Za-z_$][\w$]*\.)+[A-Z][\w$]*(?:Exception|Error|Throwable))(?::\s?(.*))?", text)
    if m:
        return Throwable(m.group(1), (m.group(2) or "").strip())
    m = re.match(r"^([A-Za-z_$][\w$.]*)(?::\s?(.*))?$", text)
    if m:
        return Throwable(m.group(1), (m.group(2) or "").strip())
    return Throwable("UnknownError", text)


def _looks_like_throwable(name: str, prefix: str | None, first: bool) -> bool:
    if prefix:
        return True
    simple = name.rsplit(".", 1)[-1]
    if re.search(r"(Exception|Error|Throwable|Failure|Crash|Panic)$", simple):
        return True
    # First line of a trace: accept any dotted, capitalised type name
    # (e.g. "kotlin.NotImplementedError", "com.app.Oops").
    return first and "." in name and simple[:1].isupper()


def parse_block(report_id: str | None, body: list[str]) -> Report | InvalidBlock:
    if not report_id:
        return InvalidBlock(None, "missing report id")
    fields: dict[str, str] = {}
    i = 0
    # Header fields run until the first blank line or the first line that
    # is not "key: value" (a truncated report may have no blank line).
    while i < len(body):
        line = body[i]
        if not line.strip():
            if fields:
                i += 1
                break
            i += 1
            continue
        m = FIELD_RE.match(line)
        if not m or _looks_like_throwable(m.group(1).strip(), None, False):
            break
        key = m.group(1).strip().lower()
        fields.setdefault(key, m.group(2).strip())
        i += 1

    missing = [f for f in REQUIRED_FIELDS if not fields.get(f)]
    if missing:
        return InvalidBlock(report_id, "missing " + ", ".join(missing))
    when = parse_time(fields["time"])
    if when is None:
        return InvalidBlock(report_id, f"bad time {fields['time']!r}")
    release = fields["release"]
    crashed_raw = fields["crashed"].lower()
    if crashed_raw not in YES | NO:
        return InvalidBlock(report_id, f"bad crashed {fields['crashed']!r}")

    trace_lines = body[i:]
    chain = parse_trace(trace_lines)
    if not chain or not any(t.frames for t in chain):
        return InvalidBlock(report_id, "missing stack trace")

    user = fields.get("user", "").strip()
    user = None if user.lower() in MISSING_USER else user
    return Report(
        id=report_id,
        time=when,
        release=release,
        user=user,
        device=fields["device"],
        crashed=crashed_raw in YES,
        chain=chain,
        raw_trace="\n".join(l for l in trace_lines).strip("\n"),
    )


def parse_lines(lines: Iterable[str]) -> Iterator[Report | InvalidBlock]:
    for rid, body in split_blocks(lines):
        try:
            yield parse_block(rid, body)
        except Exception as exc:  # defensive: never let one block kill a run
            yield InvalidBlock(rid, f"unparseable ({type(exc).__name__})")


def parse_file(path: str) -> Iterator[Report | InvalidBlock]:
    with open(path, encoding="utf-8-sig", errors="replace") as fh:
        yield from parse_lines(fh)
