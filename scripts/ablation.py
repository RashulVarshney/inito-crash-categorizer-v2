"""Ablation study: how much does each grouping rule contribute?

Usage: python3 scripts/ablation.py data/labelled-sample.txt

Each variant builds a grouping key per report and is scored against the
issue_id labels. The numbers are quoted in DESIGN.md.
"""
from __future__ import annotations

import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from crashcat.evaluate import evaluate, read_labels  # noqa: E402
from crashcat.parser import Report, parse_file  # noqa: E402
from crashcat import signature as S  # noqa: E402


def top_app(report: Report, meaningful: bool, outer: bool = True) -> list:
    root = report.root
    chain = list(reversed(report.chain)) if outer else [root]
    for t in chain:
        frames = [f for f in t.frames if (S._is_meaningful(f, root) if meaningful else S.is_app_frame(f))]
        if frames:
            return frames
    return [f for t in chain for f in t.frames][:1]


def loc(frames) -> str:
    return S.normalize_symbol(frames[0].symbol) if frames else "-"


VARIANTS = {
    "whole stack (type + every frame, no line numbers)":
        lambda r: r.root.type + "|" + "|".join(f.symbol for t in r.chain for f in t.frames),
    "outermost exception + its top app frame":
        lambda r: r.chain[0].type + "|" + loc([f for f in r.chain[0].frames if S.is_app_frame(f)]),
    "root cause + top app frame":
        lambda r: r.root.type + "|" + loc(top_app(r, meaningful=False)),
    "root cause + top 2 app frames":
        lambda r: r.root.type + "|" + "|".join(S.normalize_symbol(f.symbol) for f in top_app(r, meaningful=False)[:2]),
    "root cause + top app frame + exact message template":
        lambda r: r.root.type + "|" + loc(top_app(r, meaningful=False)) + "|" + S.message_template(r.root.message),
    "root cause + first meaningful frame (skip accessors/generated/exception factories)":
        lambda r: r.root.type + "|" + loc(top_app(r, meaningful=True)),
    "  + OutOfMemoryError at class level":
        lambda r: S.compute_signature(r).simple_type + "|" + S.compute_signature(r).location,
    "  + message shape  (= crashcat)":
        lambda r: S.compute_signature(r).key,
}


def main(path: str) -> None:
    truth = read_labels(path)
    reports = [r for r in parse_file(path) if isinstance(r, Report) and r.id in truth]
    print(f"{'variant':<88} {'issues':>6} {'pairP':>7} {'pairR':>7} {'pairF1':>7} {'B3-F1':>7}")
    for name, fn in VARIANTS.items():
        pred = {r.id: fn(r) for r in reports}
        e = evaluate(pred, truth)
        print(f"{name:<88} {e.clusters:>6} {e.pairwise_precision:>7.3f} {e.pairwise_recall:>7.3f} "
              f"{e.pairwise_f1:>7.3f} {e.bcubed_f1:>7.3f}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else "data/labelled-sample.txt")
