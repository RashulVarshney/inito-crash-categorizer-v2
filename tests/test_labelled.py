"""Claims checked against the real labelled sample (tests/fixtures/labelled-sample.txt).

* grouping matches the 37 hand-labelled issues exactly;
* the variations the assignment lists (line numbers, moved/renamed code,
  changing values in messages, wrapping) do not change any report's issue;
* a release that renames or moves the crashing code keeps every issue's id,
  and the rename rule never merges two different labelled issues.
"""
import os
import random
import re
import sys
import unittest

from crashcat.evaluate import evaluate, read_labels
from crashcat.parser import Report, parse_lines
from crashcat.signature import compute_signature

from helpers import FIXTURES, tracker

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import rename_sim  # noqa: E402

LABELLED = os.path.join(FIXTURES, "labelled-sample.txt")


def split_blocks(text: str) -> list[str]:
    return [b for b in re.split(r"(?m)^(?==== report )", text) if b.startswith("=== report")]


def keys_of(text: str) -> dict[str, str]:
    return {r.id: compute_signature(r).key for r in parse_lines(text.splitlines()) if isinstance(r, Report)}


class LabelledSampleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with open(LABELLED, encoding="utf-8") as fh:
            cls.text = fh.read()
        cls.truth = read_labels(LABELLED)
        cls.keys = keys_of(cls.text)

    def test_grouping_matches_labels(self):
        t = tracker()
        res = t.ingest_text(self.text)
        self.assertEqual(res.added, 500)
        predicted = {r["id"]: r["issue_id"] for r in t.store.db.execute("SELECT id, issue_id FROM reports")}
        e = evaluate(predicted, self.truth)
        self.assertEqual((e.pairwise_precision, e.pairwise_recall), (1.0, 1.0), e.summary())
        self.assertEqual(e.clusters, 37)

    def _assert_keys_unchanged(self, transform):
        rnd = random.Random(1)
        changed = "".join(transform(b, rnd) for b in split_blocks(self.text))
        after = keys_of(changed)
        self.assertEqual(set(after), set(self.keys))
        diffs = [rid for rid in self.keys if after[rid] != self.keys[rid]]
        self.assertEqual(diffs, [], f"{len(diffs)} reports changed issue")

    def test_line_numbers_change(self):
        self._assert_keys_unchanged(
            lambda b, rnd: re.sub(r":(\d+)\)", lambda m: f":{int(m.group(1)) + rnd.randint(-30, 30) + 31})", b))

    def test_code_moves_to_other_packages(self):
        self._assert_keys_unchanged(lambda b, rnd: b.replace("com.driftwood.journal.", "com.driftwood.journal.core.v2."))

    def test_values_in_messages_change(self):
        def change_values(block, rnd):
            head, _, body = block.partition("\n\n")
            first, _, rest = body.partition("\n")
            first = re.sub(r"\d", lambda m: str(rnd.randint(0, 9)), first)
            first = re.sub(r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
                           "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0", first)
            return f"{head}\n\n{first}\n{rest}"
        self._assert_keys_unchanged(change_values)

    def test_errors_get_wrapped(self):
        def wrap(block, rnd):
            head, _, body = block.partition("\n\n")
            body = body.rstrip("\n")
            wrapper = ("java.lang.RuntimeException: java.lang.reflect.InvocationTargetException\n"
                       "\tat com.android.internal.os.RuntimeInit$MethodAndArgsCaller.run(RuntimeInit.java:558)\n"
                       "\tat com.android.internal.os.ZygoteInit.main(ZygoteInit.java:936)\n"
                       "Caused by: ")
            return f"{head}\n\n{wrapper}{body}\n\n"
        self._assert_keys_unchanged(wrap)

    def test_whitespace_and_line_endings(self):
        self._assert_keys_unchanged(lambda b, rnd: b.replace("\t", "    ").replace("\n", "\r\n"))

    def test_renamed_code_keeps_issue_ids(self):
        for change in ("line shift", "package move", "method rename", "class rename", "extract method"):
            kept, total = rename_sim.run(LABELLED, change)
            self.assertEqual(kept, total, change)

    def test_rename_rule_never_merges_different_issues(self):
        merged, pairs = rename_sim.false_merges(LABELLED)
        self.assertEqual(merged, 0)
        self.assertEqual(pairs, 37 * 36)


if __name__ == "__main__":
    unittest.main()
