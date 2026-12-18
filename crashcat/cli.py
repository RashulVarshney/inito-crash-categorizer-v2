"""Command-line interface.

    crashcat ingest FILE [FILE ...]   process weekly files in order
    crashcat issues                   ranked issue list after the latest file
    crashcat show ISSUE               full details of one issue
    crashcat reports ISSUE            every report in an issue
    crashcat report REPORT_ID         one report with its stack trace
    crashcat files                    files processed so far
    crashcat reset                    forget everything
    crashcat evaluate LABELLED_FILE   grouping accuracy against issue_id labels
"""
from __future__ import annotations

import argparse
import sys

from . import render
from .grouping import Tracker
from .issues import build_issue_views
from .store import Store


def _store(args) -> Store:
    return Store(args.db)


def cmd_ingest(args) -> int:
    store = _store(args)
    tracker = Tracker(store)
    for path in args.files:
        try:
            result = tracker.ingest_file(path)
        except OSError as exc:
            print(f"error: cannot read {path}: {exc}", file=sys.stderr)
            return 1
        print(render.file_summary(result))
        print()
        if not args.quiet:
            print(render.issue_table(build_issue_views(store), top=args.top or None))
            print()
    return 0


def cmd_issues(args) -> int:
    store = _store(args)
    views = build_issue_views(store)
    if args.status:
        views = [v for v in views if v.status == args.status]
    files = store.files()
    if files:
        print(render.bold(f"After file #{files[-1].seq}: {files[-1].name}"))
    else:
        print("No files processed yet. Run: crashcat ingest <file>")
        return 0
    print(render.issue_table(views, top=args.top or None))
    return 0


def _resolve_issue(store: Store, ident: str) -> str | None:
    """Accepts a full id, an unambiguous id prefix, or a rank from the list."""
    if ident.isdigit() and len(ident) <= 4:
        views = build_issue_views(store)
        idx = int(ident) - 1
        if 0 <= idx < len(views):
            return views[idx].id
    matches = store.find_issue(ident if ident.upper().startswith("ISS-") else "ISS-" + ident)
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        print(f"ambiguous issue id {ident!r}: {', '.join(matches[:5])}", file=sys.stderr)
    else:
        print(f"no issue {ident!r}", file=sys.stderr)
    return None


def cmd_show(args) -> int:
    store = _store(args)
    iid = _resolve_issue(store, args.issue)
    if not iid:
        return 1
    views = build_issue_views(store)
    rank = next(i for i, v in enumerate(views, 1) if v.id == iid)
    v = views[rank - 1]
    files = {f.seq: f.name for f in store.files()}
    b = render.bold
    print(b(f"{v.id}  {v.title}"))
    print(f"  rank            : #{rank} of {len(views)}")
    print(f"  status          : {render.c(v.status, render.STATUS_COLOR.get(v.status, '0'))}")
    print(f"  kind            : {v.kind} ({v.crashes} of {v.reports} reports crashed the app)")
    print(f"  reports / users : {v.reports} reports, {v.users} users (all files)")
    print(f"  latest file     : {v.now_reports} reports, {v.now_people} people, impact {v.impact:.1f}")
    print(f"  first report    : {v.first_time}")
    print(f"  last report     : {v.last_time}")
    print(f"  releases        : {', '.join(v.releases)}")
    seen_in = ", ".join(f"#{s} {files.get(s, '?')}" for s in v.file_seqs)
    print(f"  seen in files   : {seen_in}")
    print(b("  signatures (how reports are matched to this issue):"))
    for s in sorted(store.signatures_for_issue(iid), key=lambda s: s.first_seq):
        how = "founding signature" if s.matched_by == "founder" else "matched as moved/renamed code"
        print(f"    - {s.simple_type} at {s.location}  [{s.min_release}..{s.max_release}, {s.reports} reports, {how}]")
        if s.template:
            print(f"      message: {s.template}")
    ex = store.example_report(iid)
    if ex is not None:
        print(b(f"  example stack trace (report {ex['id']}, release {ex['release']}, {ex['time']}):"))
        for line in ex["trace"].splitlines():
            print("    " + line)
    print(render.c(f"  all reports: crashcat reports {v.id}", "90"))
    return 0


def cmd_reports(args) -> int:
    store = _store(args)
    iid = _resolve_issue(store, args.issue)
    if not iid:
        return 1
    rows = store.reports_for_issue(iid, limit=args.limit or None, offset=args.offset)
    files = {f.seq: f.name for f in store.files()}
    print(render.bold(f"{'REPORT':<12}  {'TIME':<20}  {'RELEASE':<8}  {'USER':<9}  {'CRASHED':<7}  {'FILE':<18}  DEVICE"))
    for r in rows:
        print(f"{r['id']:<12}  {r['time']:<20}  {r['release']:<8}  {(r['user'] or '-'):<9}  "
              f"{'yes' if r['crashed'] else 'no':<7}  {files.get(r['file_seq'], '?'):<18}  {r['device']}")
    total = store.db.execute("SELECT COUNT(*) FROM reports WHERE issue_id = ?", (iid,)).fetchone()[0]
    print(render.c(f"  {len(rows)} of {total} reports shown. Full trace: crashcat report <REPORT>", "90"))
    return 0


def cmd_report(args) -> int:
    store = _store(args)
    r = store.report(args.report_id)
    if r is None:
        print(f"no report {args.report_id!r}", file=sys.stderr)
        return 1
    print(render.bold(f"=== report {r['id']} ===  (issue {r['issue_id']})"))
    print(f"time: {r['time']}\nrelease: {r['release']}\nuser: {r['user'] or '-'}\n"
          f"device: {r['device']}\ncrashed: {'yes' if r['crashed'] else 'no'}\n")
    print(r["trace"])
    return 0


def cmd_files(args) -> int:
    store = _store(args)
    files = store.files()
    if not files:
        print("No files processed yet.")
    for f in files:
        print(f"#{f.seq}  {f.name:<24} added={f.added:<6} duplicates={f.duplicates:<4} invalid={f.invalid:<4} {f.processed_at}")
    return 0


def cmd_reset(args) -> int:
    store = _store(args)
    store.reset()
    print(f"State cleared ({store.path}). The next file processed is file #1.")
    return 0


def cmd_evaluate(args) -> int:
    from .evaluate import evaluate, read_labels
    from .parser import Report, parse_file

    truth = read_labels(args.file)
    store = Store(":memory:")
    tracker = Tracker(store)
    tracker.ingest_file(args.file)
    predicted = {r["id"]: r["issue_id"] for r in store.db.execute("SELECT id, issue_id FROM reports")}
    if not truth:
        print("no issue_id labels found", file=sys.stderr)
        return 1
    print(evaluate(predicted, truth).summary())
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="crashcat", description="Group crash reports into issues and track them across weekly files.")
    p.add_argument("--db", help="state database path (default: .crashcat/state.db, or $CRASHCAT_DB)")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("ingest", help="process one or more weekly files, in the order given")
    s.add_argument("files", nargs="+")
    s.add_argument("--top", type=int, default=0, help="show only the top N issues after each file (0 = all)")
    s.add_argument("--quiet", action="store_true", help="print only the file summaries")
    s.set_defaults(func=cmd_ingest)

    s = sub.add_parser("issues", help="ranked issue list after the latest file")
    s.add_argument("--top", type=int, default=0)
    s.add_argument("--status", choices=["new", "ongoing", "back", "quiet"])
    s.set_defaults(func=cmd_issues)

    s = sub.add_parser("show", help="details of one issue (id, id prefix, or rank number)")
    s.add_argument("issue")
    s.set_defaults(func=cmd_show)

    s = sub.add_parser("reports", help="list the reports of one issue")
    s.add_argument("issue")
    s.add_argument("--limit", type=int, default=0, help="max rows (0 = all)")
    s.add_argument("--offset", type=int, default=0)
    s.set_defaults(func=cmd_reports)

    s = sub.add_parser("report", help="show one report with its full stack trace")
    s.add_argument("report_id")
    s.set_defaults(func=cmd_report)

    s = sub.add_parser("files", help="list processed files")
    s.set_defaults(func=cmd_files)

    s = sub.add_parser("reset", help="clear all state")
    s.set_defaults(func=cmd_reset)

    s = sub.add_parser("evaluate", help="measure grouping against a labelled file (does not touch state)")
    s.add_argument("file")
    s.set_defaults(func=cmd_evaluate)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except BrokenPipeError:  # e.g. piped into `head`
        return 0


if __name__ == "__main__":
    sys.exit(main())
