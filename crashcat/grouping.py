"""Assign reports to issues and keep issue identity across files.

Two steps decide which issue a report belongs to:

1. **Exact key.** Reports whose :class:`~crashcat.signature.Signature` keys
   are equal (same root-cause type, same blame location, same message
   shape) belong to the same issue. Every key ever seen is stored with the
   issue it maps to, so later files resolve known keys with a lookup.

2. **Rename matching.** A key that has never been seen may still be an
   existing issue whose code was moved or renamed in a new release. It is
   attached to an existing signature when all of these hold:

   * same root-cause exception type and the same message template, so the
     error itself is unchanged;
   * their top app frames overlap by at least half, so part of the call path
     survived the rename;
   * the new key only appears in releases *newer* than every release the
     old key appeared in, so the old code path stopped producing reports
     when the new one started. Two keys seen in the same release are
     different code running side by side, and so are never merged.
"""
from __future__ import annotations

import hashlib
import os
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .parser import InvalidBlock, Report, parse_lines
from .signature import Signature, compute_signature
from .store import FileRow, SignatureRow, Store

GENERIC_METHODS = {
    "invoke", "invokeSuspend", "run", "call", "apply", "accept", "get", "onCreate",
    "onResume", "onStart", "onBind", "onClick", "execute", "doWork", "main", "<init>",
}
RENAME_MIN_OVERLAP = 0.5


@dataclass
class FileResult:
    seq: int
    name: str
    added: int = 0
    duplicates: int = 0
    invalid: int = 0
    new_issues: list[str] = field(default_factory=list)
    renames: list[tuple[str, str]] = field(default_factory=list)  # (new key, issue id)
    invalid_reasons: dict[str, int] = field(default_factory=dict)
    already_processed_as: int | None = None


def release_tuple(release: str | None) -> tuple[int, ...] | None:
    if not release:
        return None
    parts = re.findall(r"\d+", release.split("-")[0].split("+")[0])
    return tuple(int(p) for p in parts) if parts else None


def _max_release(a: str | None, b: str | None) -> str | None:
    ta, tb = release_tuple(a), release_tuple(b)
    if ta is None:
        return b
    if tb is None:
        return a
    return a if ta >= tb else b


def _min_release(a: str | None, b: str | None) -> str | None:
    ta, tb = release_tuple(a), release_tuple(b)
    if ta is None:
        return b
    if tb is None:
        return a
    return a if ta <= tb else b


def _class_words(cls: str) -> set[str]:
    """``DraftRepository$Companion`` -> {"draft", "repository", "companion"}."""
    return {w.lower() for w in re.findall(r"[A-Z]?[a-z]+|[A-Z]+(?![a-z])|\d+", cls)}


def frame_similarity(a: str, b: str) -> float:
    """1 for the same frame; 0.5 when the frame looks renamed: same class with
    another method, or the same method in a class that was renamed (shares
    most of its words) or moved (distinctive method name)."""
    if a == b:
        return 1.0
    ca, _, ma = a.rpartition(".")
    cb, _, mb = b.rpartition(".")
    if ca and ca == cb:
        return 0.5
    if ma == mb:
        wa, wb = _class_words(ca), _class_words(cb)
        if wa and wb and len(wa & wb) / len(wa | wb) >= 0.5:
            return 0.5
        if ma not in GENERIC_METHODS and len(ma) > 3:
            return 0.5
    return 0.0


def frame_overlap(a: tuple[str, ...], b: tuple[str, ...]) -> float:
    """Overlap coefficient with partial credit, in [0, 1]."""
    if not a or not b:
        return 0.0
    short, long_ = (a, b) if len(a) <= len(b) else (b, a)
    used: set[int] = set()
    total = 0.0
    for fa in short:
        best, best_j = 0.0, -1
        for j, fb in enumerate(long_):
            if j in used:
                continue
            s = frame_similarity(fa, fb)
            if s > best:
                best, best_j = s, j
        if best_j >= 0:
            used.add(best_j)
            total += best
    return total / len(short)


def _code_names(frames: tuple[str, ...]) -> set[str]:
    names: set[str] = set()
    for frame in frames:
        cls, _, method = frame.rpartition(".")
        names |= {n for n in (cls.split("$")[0], method) if len(n) > 3}
    return names


def _loose_template(template: str, code_names: set[str]) -> str:
    """Template with package prefixes removed and the given code names
    wildcarded, so a message that names the code that was moved or renamed
    (``... method com.app.ThemeManager.apply``) still matches. Other names
    are kept: *which* object was null is part of the error."""
    t = re.sub(r"\b(?:[a-z_][\w]*\.)+(?=[A-Z])", "", template)
    for name in sorted(code_names, key=len, reverse=True):
        t = re.sub(rf"\b{re.escape(name)}\b", "<code>", t)
    return t


def is_rename(new: SignatureRow, old: SignatureRow) -> float:
    """Score > 0 when ``new`` looks like ``old`` after a move/rename."""
    if new.simple_type != old.simple_type:
        return 0.0
    names = _code_names(new.frames) | _code_names(old.frames)
    if _loose_template(new.template, names) != _loose_template(old.template, names):
        return 0.0
    new_min, old_max = release_tuple(new.min_release), release_tuple(old.max_release)
    if new_min is None or old_max is None or not new_min > old_max:
        return 0.0
    overlap = frame_overlap(new.frames, old.frames)
    return overlap if overlap >= RENAME_MIN_OVERLAP else 0.0


def make_title(simple_type: str, location: str, template: str) -> str:
    # Shorten fully qualified names inside the message: com.a.b.Foo -> Foo
    template = re.sub(r"\b(?:[a-z_][\w]*\.){2,}([A-Z][\w$]*)", r"\1", template)
    if len(template) > 80:
        template = template[:77].rstrip() + "..."
    where = location if location != "-" else "framework code"
    head = f"{simple_type} in {where}"
    return f"{head}: {template}" if template else head


@dataclass
class _KeyStats:
    """What one file contributed to one signature key."""

    sig: Signature
    count: int = 0
    min_release: str | None = None
    max_release: str | None = None

    def add(self, release: str) -> None:
        self.count += 1
        self.min_release = _min_release(self.min_release, release)
        self.max_release = _max_release(self.max_release, release)


class _HashingLines:
    """Iterate a binary file as text lines while hashing its bytes."""

    def __init__(self, fh):
        self.fh = fh
        self.sha = hashlib.sha256()
        self.first = True

    def __iter__(self):
        for raw in self.fh:
            self.sha.update(raw)
            line = raw.decode("utf-8", errors="replace")
            if self.first:
                line, self.first = line.lstrip("\ufeff"), False
            yield line


class Tracker:
    """Ingests files into a :class:`Store`, one transaction per file.

    Reports are streamed: they are parsed, checked for duplicates and
    written in batches, so memory holds one batch plus one small record per
    signature key, never the whole file.
    """

    BATCH = 5000

    def __init__(self, store: Store):
        self.store = store

    # -- public API --------------------------------------------------------
    def ingest_file(self, path: str) -> FileResult:
        with open(path, "rb") as fh:
            lines = _HashingLines(fh)
            return self._ingest(lines, os.path.basename(path), os.path.abspath(path), lambda: lines.sha.hexdigest())

    def ingest_text(self, text: str, name: str = "<text>", path: str = "<text>") -> FileResult:
        sha = hashlib.sha256(text.encode()).hexdigest()
        return self._ingest(text.splitlines(), name, path, lambda: sha)

    # -- steps ---------------------------------------------------------------
    def _ingest(self, lines, name: str, path: str, sha_fn) -> FileResult:
        seq = self.store.next_file_seq()
        result = FileResult(seq=seq, name=name)
        stats: dict[str, _KeyStats] = {}
        reasons: dict[str, int] = defaultdict(int)
        with self.store.transaction():  # all of the file, or none of it
            batch: list[Report] = []
            for item in parse_lines(lines):
                if isinstance(item, InvalidBlock):
                    result.invalid += 1
                    reasons[re.sub(r"\s*'.*$", "", item.reason)] += 1
                    continue
                batch.append(item)
                if len(batch) >= self.BATCH:
                    self._store_batch(batch, seq, stats, result)
                    batch = []
            self._store_batch(batch, seq, stats, result)
            result.invalid_reasons = dict(reasons)

            key_to_issue = self._resolve_keys(stats, seq, result)
            for key, issue_id in key_to_issue.items():
                self.store.assign_issue(seq, key, issue_id)

            sha = sha_fn()
            previous = self.store.file_with_hash(sha)
            if previous:
                result.already_processed_as = previous.seq
            self.store.add_file(FileRow(
                seq=seq, name=name, path=path, sha256=sha,
                processed_at=datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                added=result.added, duplicates=result.duplicates, invalid=result.invalid,
            ))
        return result

    def _store_batch(self, batch: list[Report], seq: int, stats: dict[str, _KeyStats],
                     result: FileResult) -> None:
        """Drop duplicates (against everything stored so far, including
        earlier batches of this file) and write the rest, issue unassigned."""
        if not batch:
            return
        seen = self.store.existing_report_ids(r.id for r in batch)
        rows = []
        for rep in batch:
            if rep.id in seen:
                result.duplicates += 1
                continue
            seen.add(rep.id)
            sig = compute_signature(rep)
            stats.setdefault(sig.key, _KeyStats(sig)).add(rep.release)
            rows.append((
                rep.id, "", sig.key, seq,
                rep.time.strftime("%Y-%m-%dT%H:%M:%SZ"), rep.release, rep.user,
                rep.device, int(rep.crashed), rep.raw_trace,
            ))
        self.store.add_reports(rows)
        result.added += len(rows)

    def _resolve_keys(self, stats: dict[str, _KeyStats], seq: int, result: FileResult) -> dict[str, str]:
        key_to_issue: dict[str, str] = {}
        # 1. Update every known signature with this file's releases first, so
        #    rename checks see the full release range of known keys.
        rows: dict[str, SignatureRow] = {}
        for key, st in stats.items():
            existing = self.store.signature(key)
            if existing:
                existing.min_release = _min_release(existing.min_release, st.min_release)
                existing.max_release = _max_release(existing.max_release, st.max_release)
                existing.reports += st.count
                self.store.upsert_signature(existing)
                key_to_issue[key] = existing.issue_id
            else:
                sig = st.sig
                rows[key] = SignatureRow(
                    key=key, issue_id="", simple_type=sig.simple_type, location=sig.location,
                    shape=sig.shape, template=sig.template, frames=sig.frames,
                    min_release=st.min_release, max_release=st.max_release, first_seq=seq,
                    reports=st.count, matched_by="founder",
                )

        # 2. Resolve unseen keys, oldest release first, so an old code path
        #    founds the issue and its renamed successor joins it.
        order = sorted(rows, key=lambda k: (release_tuple(rows[k].min_release) or (), -rows[k].reports, k))
        for key in order:
            row = rows[key]
            match = self._best_rename_match(row)
            if match is not None:
                row.issue_id = match.issue_id
                row.matched_by = "rename"
                result.renames.append((key, match.issue_id))
            else:
                row.issue_id = self._new_issue_id(stats[key].sig)
                self.store.add_issue(row.issue_id, make_title(row.simple_type, row.location, row.template),
                                     row.simple_type, seq)
                result.new_issues.append(row.issue_id)
            self.store.upsert_signature(row)
            key_to_issue[key] = row.issue_id
        return key_to_issue

    def _best_rename_match(self, row: SignatureRow) -> SignatureRow | None:
        best, best_score = None, 0.0
        for cand in self.store.signatures(row.simple_type):
            if cand.key == row.key:
                continue
            score = is_rename(row, cand)
            if score > best_score:
                best, best_score = cand, score
        return best

    def _new_issue_id(self, sig: Signature) -> str:
        """Derived from the founding signature, so the same data always yields
        the same IDs, even after a reset; extended on the (unlikely) collision."""
        h = sig.key_hash.upper()
        for length in range(6, len(h) + 1):
            candidate = f"ISS-{h[:length]}"
            if not self.store.issue_exists(candidate):
                return candidate
        raise RuntimeError("issue id space exhausted")  # pragma: no cover
