"""Read model: issues with cumulative stats, status and importance.

Importance ("who is hurting the most right now") is measured on the most
recently processed file only:

    impact = people who crashed  +  CAUGHT_WEIGHT x people who only hit a caught error

* "People" are distinct user IDs. Reports with no user ID are added as
  the number of distinct devices among them: a conservative estimate that
  stops one anonymous device in a crash loop from counting as dozens of
  people.
* A crash ends the session and can lose data; a caught error usually
  degrades one feature, so it weighs less.
* Issues with no reports in the latest file have impact 0 "right now" and
  sort below every active issue, ordered by their impact when last seen.
"""
from __future__ import annotations

from dataclasses import dataclass

from .grouping import make_title, release_tuple
from .store import Store

CAUGHT_WEIGHT = 0.25

STATUS_NEW, STATUS_ONGOING, STATUS_BACK, STATUS_QUIET = "new", "ongoing", "back", "quiet"


def status_for(file_seqs: set[int], current: int) -> str:
    if current not in file_seqs:
        return STATUS_QUIET
    earlier = {s for s in file_seqs if s < current}
    if not earlier:
        return STATUS_NEW
    if current - 1 in file_seqs:
        return STATUS_ONGOING
    return STATUS_BACK


@dataclass
class IssueView:
    id: str
    title: str
    status: str
    reports: int
    users: int
    first_time: str
    last_time: str
    releases: list[str]
    crashes: int
    # latest-file numbers
    now_reports: int
    now_users: int
    now_crash_people: int
    now_people: int
    impact: float
    last_impact: float      # impact in the latest file the issue appeared in
    file_seqs: list[int]

    @property
    def kind(self) -> str:
        if self.crashes == self.reports:
            return "crash"
        if self.crashes == 0:
            return "caught"
        return "mixed"


def _impact(row) -> tuple[float, int, int]:
    if row is None:
        return 0.0, 0, 0
    crash_people = row["crash_users"] + row["anon_crash_people"]
    people = row["users"] + row["anon_people"]
    caught_only = people - crash_people
    return crash_people + CAUGHT_WEIGHT * caught_only, crash_people, people


def build_issue_views(store: Store) -> list[IssueView]:
    """All issues, most important first."""
    current = store.latest_file_seq()
    totals = store.issue_totals()
    releases = store.issue_releases()
    seqs = store.issue_file_seqs()
    now = store.file_counts(current) if current else {}
    per_file_cache: dict[int, dict] = {current: now}
    latest_sig = {}
    for sig in store.signatures():
        best = latest_sig.get(sig.issue_id)
        rank = (release_tuple(sig.max_release) or (), sig.reports)
        if best is None or rank > best[0]:
            latest_sig[sig.issue_id] = (rank, sig)

    views = []
    for issue in store.db.execute("SELECT * FROM issues"):
        iid = issue["id"]
        t = totals.get(iid)
        if t is None:
            continue
        file_seqs = seqs.get(iid, set())
        impact, crash_people, people = _impact(now.get(iid))
        last_seq = max(file_seqs)
        if last_seq not in per_file_cache:
            per_file_cache[last_seq] = store.file_counts(last_seq)
        last_impact = _impact(per_file_cache[last_seq].get(iid))[0]
        n = now.get(iid)
        views.append(IssueView(
            id=iid,
            # Title follows the newest code location; the ID never changes.
            title=(make_title(latest_sig[iid][1].simple_type, latest_sig[iid][1].location,
                              latest_sig[iid][1].template) if iid in latest_sig else issue["title"]),
            status=status_for(file_seqs, current),
            reports=t["reports"],
            users=t["users"],
            first_time=t["first_time"],
            last_time=t["last_time"],
            releases=sorted(releases.get(iid, []), key=lambda r: release_tuple(r) or ()),
            crashes=t["crashes"] or 0,
            now_reports=n["reports"] if n else 0,
            now_users=n["users"] if n else 0,
            now_crash_people=crash_people,
            now_people=people,
            impact=impact,
            last_impact=last_impact,
            file_seqs=sorted(file_seqs),
        ))
    views.sort(key=lambda v: (-v.impact, -v.last_impact, -v.users, v.id))
    return views
