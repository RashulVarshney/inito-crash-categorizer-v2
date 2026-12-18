"""Reduce a report to the features that identify its underlying issue.

A :class:`Signature` answers "what broke, where, and how did the error
describe itself", with everything that varies between occurrences of the
same bug (line numbers, packages, lambda indices, ids and numbers in
messages, wrapper exceptions, deep callers) stripped away.

Its ``key`` is the exact grouping key. Two reports with equal keys are the
same issue. Reports whose keys differ can still be merged later by the
rename matcher in :mod:`crashcat.grouping`, which uses ``frames`` and
``template``.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from .parser import Frame, Report, Throwable

# Frames from these packages belong to the platform or to well-known
# libraries. A bug is almost never *in* them; it is in the app code that
# called them.
FRAMEWORK_PREFIXES = (
    "java.", "javax.", "jdk.", "sun.", "com.sun.", "kotlin.", "kotlinx.",
    "android.", "androidx.", "com.android.", "dalvik.", "libcore.",
    "org.apache.", "org.json.", "org.xml.", "org.w3c.", "org.xmlpull.",
    "org.jetbrains.", "org.chromium.", "org.intellij.",
    "com.google.", "com.squareup.", "okhttp3.", "okio.", "retrofit2.",
    "io.reactivex.", "rx.", "dagger.", "hilt_aggregated_deps.",
    "com.facebook.", "com.bumptech.glide.", "coil.", "io.coil_kt.",
    "com.fasterxml.", "io.ktor.", "io.grpc.", "io.sentry.", "io.flutter.",
    "com.crashlytics.", "net.sqlcipher.", "org.koin.", "timber.",
    "com.airbnb.", "io.realm.", "org.greenrobot.", "junit.", "org.junit.",
)

# Generated or synthetic code: the bug is in whoever called it.
GENERATED_CLASS_RE = re.compile(
    r"(_Impl|_Factory|_MembersInjector|_HiltModules|_ViewBinding)(\$|$)"
    r"|(^|\.)(Hilt_|Dagger[A-Z])|\$\$"
)
# Trivial accessors (Kotlin property getters, Java bean getters/setters).
# A crash inside one is caused by its caller touching it at the wrong time.
ACCESSOR_RE = re.compile(r"^(get|set|is)[A-Z0-9_]\w*$")
SYNTHETIC_METHOD_RE = re.compile(r"^access\$")

# Resource-exhaustion errors are thrown wherever the last straw happens to
# be, so the exact method is noise; the class doing the work is not.
CLASS_LEVEL_TYPES = {"OutOfMemoryError"}

TOP_FRAMES = 6  # frames kept for similarity matching

UUID_RE = re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")
HEX_RE = re.compile(r"\b0x[0-9a-fA-F]+\b|#[0-9a-fA-F]{3,}\b|\b(?=[0-9a-fA-F]*\d)(?=[0-9a-fA-F]*[a-fA-F])[0-9a-fA-F]{4,}\b")
NUM_RE = re.compile(r"(?<![A-Za-z])[-+]?\d+(?:[.,]\d+)*")
QUOTED_RE = re.compile(r"(\"[^\"]*\"|'[^']*')")
WORD_RE = re.compile(r"[A-Za-z0-9_]+(?:[-.][A-Za-z0-9_]+)*")


def is_app_frame(frame: Frame) -> bool:
    return not frame.symbol.startswith(FRAMEWORK_PREFIXES)


def normalize_symbol(symbol: str) -> str:
    """``com.app.feed.Adapter$bind$1.invokeSuspend`` -> ``Adapter$bind$*.invokeSuspend``.

    Packages are dropped so that moving a class between packages does not
    change the issue; anonymous-class / lambda indices are wildcarded
    because they shift whenever a lambda is added above them.
    """
    cls, _, method = symbol.rpartition(".")
    simple = cls.rsplit(".", 1)[-1] if cls else ""
    simple = re.sub(r"\$\d+", "$*", simple)
    method = re.sub(r"\$\d+$", "", method)
    method = re.sub(r"\$(lambda|default)[-$]?\d*.*$", "", method)
    method = re.sub(r"^lambda\$(\w+)\$\d+$", r"lambda$\1", method)
    return f"{simple}.{method}" if simple else method


def _is_meaningful(frame: Frame, root: Throwable) -> bool:
    if not is_app_frame(frame):
        return False
    cls = frame.cls
    if cls == root.type or cls.startswith(root.type + "$"):
        return False  # the exception's own constructor / factory
    if GENERATED_CLASS_RE.search(cls) or SYNTHETIC_METHOD_RE.match(frame.method):
        return False
    if ACCESSOR_RE.match(frame.method):
        return False
    return True


def blame_frames(report: Report) -> list[Frame]:
    """The app frames that best describe where the bug is, crash point first.

    Searches the root cause first, then each wrapper outward (a root cause
    printed as ``... 12 more`` often has no app frames of its own).
    Falls back to any app frame, then to any frame at all, so every valid
    report gets a location.
    """
    root = report.root
    for throwable in reversed(report.chain):
        meaningful = [f for f in throwable.frames if _is_meaningful(f, root)]
        if meaningful:
            return meaningful
    for throwable in reversed(report.chain):
        app = [f for f in throwable.frames if is_app_frame(f)]
        if app:
            return app
    for throwable in reversed(report.chain):
        if throwable.frames:
            return throwable.frames[:TOP_FRAMES]
    return []


def message_template(message: str) -> str:
    """Human-readable message with variable values replaced by ``<*>``.

    ``Draft 99343e91-... already committed`` -> ``Draft <*> already committed``.
    """
    first = message.strip().split("\n", 1)[0][:5000]
    first = UUID_RE.sub("<*>", first)
    first = HEX_RE.sub("<*>", first)
    first = NUM_RE.sub("<*>", first)
    # Truncate only after normalising, so a longer value cannot push the
    # message's own structure past the cut-off.
    return re.sub(r"\s+", " ", first).strip()[:300]


def message_shape(message: str) -> str:
    """The punctuation skeleton of a message: every word becomes ``a``.

    Values that vary *within* one issue (``VIDEO``/``CHECKLIST``, ids,
    counts, tag names) collapse to the same shape, while messages with a
    different *structure* stay apart -- e.g. a date that failed to parse
    as ``'2026-11-01T11:33:29'`` (shape ``'a:a:a'``) versus ``'01/11/2026'``
    (shape ``'a/a/a'``), or ``GET .../v1/me`` versus
    ``GET .../v1/entries?since=..&cursor=..``.
    """
    first = message.strip().split("\n", 1)[0][:5000]
    first = UUID_RE.sub("a", first)
    first = WORD_RE.sub("a", first)
    first = re.sub(r"\s+", " ", first)
    first = re.sub(r"a(?: a)+", "a", first)
    return first.strip()[:120]


@dataclass(frozen=True)
class Signature:
    root_type: str          # fully qualified root-cause type
    location: str           # normalized blame frame (or class) or "-"
    shape: str              # message skeleton
    template: str           # message with values wildcarded
    frames: tuple[str, ...]  # normalized top meaningful frames

    @property
    def simple_type(self) -> str:
        return self.root_type.rsplit(".", 1)[-1]

    @property
    def key(self) -> str:
        return f"{self.simple_type}|{self.location}|{self.shape}"

    @property
    def key_hash(self) -> str:
        return hashlib.sha1(self.key.encode()).hexdigest()


def compute_signature(report: Report) -> Signature:
    root = report.root
    frames = blame_frames(report)
    normalized = tuple(dict.fromkeys(normalize_symbol(f.symbol) for f in frames))[:TOP_FRAMES]
    simple_type = root.simple_type
    if not frames:
        location = "-"
    elif simple_type in CLASS_LEVEL_TYPES:
        location = normalized[0].rsplit(".", 1)[0] + ".*"
    else:
        location = normalized[0]
    return Signature(
        root_type=root.type,
        location=location,
        shape=message_shape(root.message),
        template=message_template(root.message),
        frames=normalized,
    )
