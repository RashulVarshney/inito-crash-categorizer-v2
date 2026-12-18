"""Measure grouping quality against a labelled file (``issue_id:`` lines).

Reports pairwise precision/recall/F1 and B-cubed precision/recall/F1,
plus the concrete splits and merges so mistakes can be inspected.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from itertools import combinations


@dataclass
class Evaluation:
    n: int
    pairwise_precision: float
    pairwise_recall: float
    bcubed_precision: float
    bcubed_recall: float
    clusters: int
    labels: int
    merges: list[tuple[str, list[str]]] = field(default_factory=list)   # predicted -> labels
    splits: list[tuple[str, list[str]]] = field(default_factory=list)   # label -> predicted

    @staticmethod
    def f1(p: float, r: float) -> float:
        return 2 * p * r / (p + r) if p + r else 0.0

    @property
    def pairwise_f1(self) -> float:
        return self.f1(self.pairwise_precision, self.pairwise_recall)

    @property
    def bcubed_f1(self) -> float:
        return self.f1(self.bcubed_precision, self.bcubed_recall)

    def summary(self) -> str:
        lines = [
            f"reports evaluated : {self.n}",
            f"labelled issues   : {self.labels}",
            f"predicted issues  : {self.clusters}",
            f"pairwise  P={self.pairwise_precision:.4f} R={self.pairwise_recall:.4f} F1={self.pairwise_f1:.4f}",
            f"B-cubed   P={self.bcubed_precision:.4f} R={self.bcubed_recall:.4f} F1={self.bcubed_f1:.4f}",
        ]
        for pred, labs in self.merges:
            lines.append(f"  merged : {pred} contains labels {', '.join(labs)}")
        for lab, preds in self.splits:
            lines.append(f"  split  : {lab} spread over {', '.join(preds)}")
        return "\n".join(lines)


def evaluate(predicted: dict[str, str], truth: dict[str, str]) -> Evaluation:
    """``predicted`` and ``truth`` map report id -> cluster/label id."""
    ids = [i for i in truth if i in predicted]
    n = len(ids)
    pred_groups: dict[str, list[str]] = defaultdict(list)
    true_groups: dict[str, list[str]] = defaultdict(list)
    for i in ids:
        pred_groups[predicted[i]].append(i)
        true_groups[truth[i]].append(i)

    tp = sum(
        sum(c * (c - 1) // 2 for c in Counter(truth[i] for i in members).values())
        for members in pred_groups.values()
    )
    pred_pairs = sum(len(m) * (len(m) - 1) // 2 for m in pred_groups.values())
    true_pairs = sum(len(m) * (len(m) - 1) // 2 for m in true_groups.values())

    bp = br = 0.0
    for i in ids:
        same_pred = pred_groups[predicted[i]]
        same_true = true_groups[truth[i]]
        overlap = sum(1 for j in same_pred if truth[j] == truth[i])
        bp += overlap / len(same_pred)
        br += overlap / len(same_true)

    merges = [
        (p, sorted({truth[i] for i in m}))
        for p, m in pred_groups.items() if len({truth[i] for i in m}) > 1
    ]
    splits = [
        (t, sorted({predicted[i] for i in m}))
        for t, m in true_groups.items() if len({predicted[i] for i in m}) > 1
    ]
    return Evaluation(
        n=n,
        pairwise_precision=tp / pred_pairs if pred_pairs else 1.0,
        pairwise_recall=tp / true_pairs if true_pairs else 1.0,
        bcubed_precision=bp / n if n else 1.0,
        bcubed_recall=br / n if n else 1.0,
        clusters=len(pred_groups),
        labels=len(true_groups),
        merges=sorted(merges),
        splits=sorted(splits),
    )


def read_labels(path: str) -> dict[str, str]:
    from .parser import split_blocks

    labels: dict[str, str] = {}
    with open(path, encoding="utf-8", errors="replace") as fh:
        for rid, body in split_blocks(fh):
            for line in body:
                if line.lower().startswith("issue_id:") and rid:
                    labels[rid] = line.split(":", 1)[1].strip()
                    break
    return labels


def pairs_in(groups: dict[str, list[str]]):  # pragma: no cover - debugging aid
    for members in groups.values():
        yield from combinations(members, 2)
