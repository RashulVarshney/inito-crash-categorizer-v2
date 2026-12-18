"""SQLite persistence: processed files, issues, signatures and reports.

All state lives in one database file so it survives restarts. ``reset``
drops everything. Issue statistics are derived from the reports table on
read, so they can never drift from the reports they summarise.
"""
from __future__ import annotations

import json
import os
import sqlite3
from dataclasses import dataclass
from typing import Iterable, Iterator, Sequence

SCHEMA = """
CREATE TABLE IF NOT EXISTS files (
    seq          INTEGER PRIMARY KEY,
    name         TEXT NOT NULL,
    path         TEXT NOT NULL,
    sha256       TEXT NOT NULL,
    processed_at TEXT NOT NULL,
    added        INTEGER NOT NULL,
    duplicates   INTEGER NOT NULL,
    invalid      INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS issues (
    id          TEXT PRIMARY KEY,
    title       TEXT NOT NULL,
    root_type   TEXT NOT NULL,
    created_seq INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS signatures (
    key         TEXT PRIMARY KEY,
    issue_id    TEXT NOT NULL REFERENCES issues(id),
    simple_type TEXT NOT NULL,
    location    TEXT NOT NULL,
    shape       TEXT NOT NULL,
    template    TEXT NOT NULL,
    frames      TEXT NOT NULL,          -- JSON list
    min_release TEXT,
    max_release TEXT,
    first_seq   INTEGER NOT NULL,
    reports     INTEGER NOT NULL DEFAULT 0,
    matched_by  TEXT NOT NULL            -- 'founder' or 'rename'
);
CREATE TABLE IF NOT EXISTS reports (
    id        TEXT PRIMARY KEY,
    issue_id  TEXT NOT NULL REFERENCES issues(id),
    sig_key   TEXT NOT NULL,
    file_seq  INTEGER NOT NULL,
    time      TEXT NOT NULL,
    release   TEXT NOT NULL,
    user      TEXT,
    device    TEXT NOT NULL,
    crashed   INTEGER NOT NULL,
    trace     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS reports_issue_file ON reports(issue_id, file_seq);
CREATE INDEX IF NOT EXISTS reports_file_key ON reports(file_seq, sig_key);
CREATE INDEX IF NOT EXISTS signatures_type ON signatures(simple_type);
"""


@dataclass
class SignatureRow:
    key: str
    issue_id: str
    simple_type: str
    location: str
    shape: str
    template: str
    frames: tuple[str, ...]
    min_release: str | None
    max_release: str | None
    first_seq: int
    reports: int
    matched_by: str


@dataclass
class FileRow:
    seq: int
    name: str
    path: str
    sha256: str
    processed_at: str
    added: int
    duplicates: int
    invalid: int


def default_db_path() -> str:
    return os.environ.get("CRASHCAT_DB", os.path.join(".crashcat", "state.db"))


class Store:
    def __init__(self, path: str | None = None):
        self.path = path or default_db_path()
        if self.path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(self.path)), exist_ok=True)
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL" if self.path != ":memory:" else "PRAGMA journal_mode=MEMORY")
        self.db.executescript(SCHEMA)

    def close(self) -> None:
        self.db.close()

    # -- lifecycle ---------------------------------------------------------
    def reset(self) -> None:
        with self.db:
            for table in ("reports", "signatures", "issues", "files"):
                self.db.execute(f"DELETE FROM {table}")

    # -- files -------------------------------------------------------------
    def next_file_seq(self) -> int:
        row = self.db.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM files").fetchone()
        return int(row[0])

    def latest_file_seq(self) -> int:
        row = self.db.execute("SELECT COALESCE(MAX(seq), 0) FROM files").fetchone()
        return int(row[0])

    def files(self) -> list[FileRow]:
        return [FileRow(**dict(r)) for r in self.db.execute("SELECT * FROM files ORDER BY seq")]

    def file_with_hash(self, sha: str) -> FileRow | None:
        r = self.db.execute("SELECT * FROM files WHERE sha256 = ? ORDER BY seq LIMIT 1", (sha,)).fetchone()
        return FileRow(**dict(r)) if r else None

    def add_file(self, f: FileRow) -> None:
        self.db.execute(
            "INSERT INTO files VALUES (?,?,?,?,?,?,?,?)",
            (f.seq, f.name, f.path, f.sha256, f.processed_at, f.added, f.duplicates, f.invalid),
        )

    # -- reports -----------------------------------------------------------
    def existing_report_ids(self, ids: Iterable[str]) -> set[str]:
        ids = list(ids)
        found: set[str] = set()
        for i in range(0, len(ids), 500):
            chunk = ids[i : i + 500]
            q = f"SELECT id FROM reports WHERE id IN ({','.join('?' * len(chunk))})"
            found.update(r[0] for r in self.db.execute(q, chunk))
        return found

    def add_reports(self, rows: Sequence[tuple]) -> None:
        self.db.executemany("INSERT INTO reports VALUES (?,?,?,?,?,?,?,?,?,?)", rows)

    def assign_issue(self, seq: int, sig_key: str, issue_id: str) -> None:
        self.db.execute("UPDATE reports SET issue_id = ? WHERE file_seq = ? AND sig_key = ?",
                        (issue_id, seq, sig_key))

    def reports_for_issue(self, issue_id: str, limit: int | None = None, offset: int = 0) -> list[sqlite3.Row]:
        q = "SELECT * FROM reports WHERE issue_id = ? ORDER BY time, id"
        params: list = [issue_id]
        if limit is not None:
            q += " LIMIT ? OFFSET ?"
            params += [limit, offset]
        return list(self.db.execute(q, params))

    def report(self, report_id: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM reports WHERE id = ?", (report_id,)).fetchone()

    # -- issues & signatures -----------------------------------------------
    def add_issue(self, issue_id: str, title: str, root_type: str, seq: int) -> None:
        self.db.execute("INSERT INTO issues VALUES (?,?,?,?)", (issue_id, title, root_type, seq))

    def issue_exists(self, issue_id: str) -> bool:
        return self.db.execute("SELECT 1 FROM issues WHERE id = ?", (issue_id,)).fetchone() is not None

    def issue(self, issue_id: str) -> sqlite3.Row | None:
        return self.db.execute("SELECT * FROM issues WHERE id = ?", (issue_id,)).fetchone()

    def find_issue(self, prefix: str) -> list[str]:
        prefix = prefix.strip().upper()
        return [r[0] for r in self.db.execute("SELECT id FROM issues WHERE UPPER(id) LIKE ?", (prefix + "%",))]

    def signatures(self, simple_type: str | None = None) -> Iterator[SignatureRow]:
        if simple_type is None:
            rows = self.db.execute("SELECT * FROM signatures")
        else:
            rows = self.db.execute("SELECT * FROM signatures WHERE simple_type = ?", (simple_type,))
        for r in rows:
            d = dict(r)
            d["frames"] = tuple(json.loads(d["frames"]))
            yield SignatureRow(**d)

    def signature(self, key: str) -> SignatureRow | None:
        r = self.db.execute("SELECT * FROM signatures WHERE key = ?", (key,)).fetchone()
        if not r:
            return None
        d = dict(r)
        d["frames"] = tuple(json.loads(d["frames"]))
        return SignatureRow(**d)

    def upsert_signature(self, s: SignatureRow) -> None:
        self.db.execute(
            """INSERT INTO signatures VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(key) DO UPDATE SET
                 min_release = excluded.min_release,
                 max_release = excluded.max_release,
                 reports = excluded.reports""",
            (s.key, s.issue_id, s.simple_type, s.location, s.shape, s.template,
             json.dumps(list(s.frames)), s.min_release, s.max_release, s.first_seq,
             s.reports, s.matched_by),
        )

    def signatures_for_issue(self, issue_id: str) -> list[SignatureRow]:
        return [s for s in self.signatures() if s.issue_id == issue_id]

    # -- aggregates ----------------------------------------------------------
    def issue_totals(self) -> dict[str, sqlite3.Row]:
        q = """SELECT issue_id,
                      COUNT(*)              AS reports,
                      COUNT(DISTINCT user)  AS users,
                      MIN(time)             AS first_time,
                      MAX(time)             AS last_time,
                      SUM(crashed)          AS crashes
               FROM reports GROUP BY issue_id"""
        return {r["issue_id"]: r for r in self.db.execute(q)}

    def issue_releases(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for r in self.db.execute("SELECT DISTINCT issue_id, release FROM reports"):
            out.setdefault(r[0], []).append(r[1])
        return out

    def issue_file_seqs(self) -> dict[str, set[int]]:
        out: dict[str, set[int]] = {}
        for r in self.db.execute("SELECT DISTINCT issue_id, file_seq FROM reports"):
            out.setdefault(r[0], set()).add(r[1])
        return out

    def file_counts(self, seq: int) -> dict[str, sqlite3.Row]:
        """Per-issue numbers for one file, used for 'right now' ranking."""
        q = """SELECT issue_id,
                      COUNT(*)                                        AS reports,
                      COUNT(DISTINCT user)                            AS users,
                      COUNT(DISTINCT CASE WHEN crashed = 1 THEN user END) AS crash_users,
                      COUNT(DISTINCT CASE WHEN user IS NULL THEN device END) AS anon_people,
                      COUNT(DISTINCT CASE WHEN user IS NULL AND crashed = 1 THEN device END) AS anon_crash_people,
                      SUM(crashed)                                    AS crashes
               FROM reports WHERE file_seq = ? GROUP BY issue_id"""
        return {r["issue_id"]: r for r in self.db.execute(q, (seq,))}

    def example_report(self, issue_id: str) -> sqlite3.Row | None:
        """Most recent report from the newest release: the trace a developer
        would reproduce against today's code."""
        return self.db.execute(
            "SELECT * FROM reports WHERE issue_id = ? ORDER BY file_seq DESC, time DESC LIMIT 1",
            (issue_id,),
        ).fetchone()

    def commit(self) -> None:
        self.db.commit()

    def transaction(self):
        return self.db
