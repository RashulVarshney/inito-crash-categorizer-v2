"""Plain-text rendering for the terminal (colour only when attached to a TTY)."""
from __future__ import annotations

import os
import shutil
import sys

from .grouping import FileResult
from .issues import IssueView

_COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
STATUS_COLOR = {"new": "33", "ongoing": "31", "back": "35", "quiet": "90"}


def c(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _COLOR else text


def bold(text: str) -> str:
    return c(text, "1")


def short_time(iso: str) -> str:
    return iso.replace("T", " ")[:16] if iso else "-"


def releases_text(rels: list[str], limit: int = 3) -> str:
    if len(rels) <= limit:
        return ", ".join(rels)
    return f"{rels[0]} .. {rels[-1]} ({len(rels)})"


def file_summary(r: FileResult) -> str:
    lines = [bold(f"File #{r.seq}: {r.name}")]
    if r.already_processed_as:
        lines.append(c(f"  warning: identical to file #{r.already_processed_as}; its reports count as duplicates", "33"))
    lines.append(f"  reports added to issues : {r.added}")
    lines.append(f"  duplicate reports       : {r.duplicates}")
    reasons = ", ".join(f"{k}: {v}" for k, v in sorted(r.invalid_reasons.items()))
    lines.append(f"  invalid reports         : {r.invalid}" + (f"  ({reasons})" if reasons else ""))
    lines.append(f"  new issues              : {len(r.new_issues)}")
    for key, issue in r.renames:
        lines.append(c(f"  matched moved/renamed code to {issue}: {key.split('|')[1]}", "36"))
    return "\n".join(lines)


def issue_table(views: list[IssueView], top: int | None = None) -> str:
    # Truncate titles to the terminal width only when a human is looking at
    # a terminal; piped output keeps full titles.
    width = shutil.get_terminal_size((160, 40)).columns if sys.stdout.isatty() else 10_000
    shown = views[:top] if top else views
    header = f"{'#':>3}  {'ISSUE':<10}  {'STATUS':<7}  {'IMPACT':>6}  {'NOW U':>5}  {'REPORTS':>7}  {'USERS':>5}  {'FIRST SEEN':<16}  {'LAST SEEN':<16}  {'RELEASES':<22}  TITLE"
    fixed = len(header) - len("TITLE")
    title_w = max(40, width - fixed - 1)
    out = [bold(header)]
    for i, v in enumerate(shown, 1):
        status = c(f"{v.status:<7}", STATUS_COLOR.get(v.status, "0"))
        title = v.title if len(v.title) <= title_w else v.title[: title_w - 3] + "..."
        out.append(
            f"{i:>3}  {v.id:<10}  {status}  {v.impact:>6.1f}  {v.now_people:>5}  {v.reports:>7}  {v.users:>5}  "
            f"{short_time(v.first_time):<16}  {short_time(v.last_time):<16}  {releases_text(v.releases):<22}  {title}"
        )
    if top and len(views) > top:
        out.append(c(f"  ... {len(views) - top} more (use --top 0 to show all)", "90"))
    counts = {}
    for v in views:
        counts[v.status] = counts.get(v.status, 0) + 1
    out.append(
        "  " + "  ".join(f"{s}: {counts.get(s, 0)}" for s in ("new", "ongoing", "back", "quiet"))
        + f"   total issues: {len(views)}"
    )
    out.append(c("  IMPACT = people who crashed + 0.25 x people with only caught errors, in the latest file. NOW U = people affected in the latest file.", "90"))
    return "\n".join(out)
