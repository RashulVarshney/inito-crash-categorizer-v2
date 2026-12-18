"""Tracking across files: duplicates, identity, renames and statuses."""
import os
import unittest

from crashcat.grouping import Tracker, frame_overlap, release_tuple
from crashcat.issues import build_issue_views, status_for
from crashcat.store import Store

from helpers import FIXTURES, issue_of, report_text, trace, tracker

NPE_MSG = "java.lang.NullPointerException: Attempt to invoke virtual method 'java.lang.String com.example.notes.Author.getName()' on a null object reference"
OLD = trace(NPE_MSG,
            "com.example.notes.feed.FeedAdapter.bindEntry(FeedAdapter.kt:88)",
            "com.example.notes.feed.FeedAdapter.onBindViewHolder(FeedAdapter.kt:61)")
# 2.0.0 extracts bindAuthor() out of bindEntry(): the crash point moves.
EXTRACTED = trace(NPE_MSG,
                  "com.example.notes.feed.FeedAdapter.bindAuthor(FeedAdapter.kt:109)",
                  "com.example.notes.feed.FeedAdapter.bindEntry(FeedAdapter.kt:93)",
                  "com.example.notes.feed.FeedAdapter.onBindViewHolder(FeedAdapter.kt:66)")
DRAFT = "java.lang.IllegalStateException: Draft {} already committed"
DRAFT_OLD = trace(DRAFT.format("99343e91-9568-fef2-82a1-b27c6eb7dd2d"),
                  "com.example.notes.editor.DraftStore.autosave(DraftStore.kt:73)",
                  "com.example.notes.editor.EditorViewModel$onTextChanged$1.invokeSuspend(EditorViewModel.kt:96)")
# 2.0.0 renames the class *and* the method.
DRAFT_RENAMED = trace(DRAFT.format("6450130e-6411-d31a-ae13-feed23e31c9f"),
                      "com.example.notes.editor.DraftRepository.persistDraft(DraftRepository.kt:78)",
                      "com.example.notes.editor.EditorViewModel$onTextChanged$2.invokeSuspend(EditorViewModel.kt:96)")


class ReadmeExampleTest(unittest.TestCase):
    """The four-week example from the assignment, statuses after every file."""

    def test_statuses_follow_the_appendix(self):
        t = tracker()
        expected = [
            {"A": "new"},
            {"A": "ongoing", "B": "new"},
            {"A": "quiet", "B": "ongoing"},
            {"A": "back", "B": "quiet"},
        ]
        for week, want in enumerate(expected, 1):
            t.ingest_file(os.path.join(FIXTURES, f"example-week{week}.txt"))
            a, b = issue_of(t, "r_01"), (issue_of(t, "r_03") if week >= 2 else None)
            status = {v.id: v.status for v in build_issue_views(t.store)}
            got = {"A": status[a]} | ({"B": status[b]} if b else {})
            self.assertEqual(got, want, f"after week {week}")
        self.assertEqual(issue_of(t, "r_01"), issue_of(t, "r_05"))
        self.assertEqual(issue_of(t, "r_03"), issue_of(t, "r_04"))
        self.assertNotEqual(issue_of(t, "r_01"), issue_of(t, "r_03"))

    def test_status_rules(self):
        self.assertEqual(status_for({3}, 3), "new")
        self.assertEqual(status_for({2, 3}, 3), "ongoing")
        self.assertEqual(status_for({1, 3}, 3), "back")
        self.assertEqual(status_for({1, 2}, 3), "quiet")


class FileProcessingTest(unittest.TestCase):
    def test_counts_duplicates_and_invalid(self):
        t = tracker()
        npe = trace("java.lang.NullPointerException", "com.example.notes.A.b(A.kt:1)")
        week1 = report_text("r_1", npe) + report_text("r_2", npe) + report_text("r_1", npe) \
            + "=== report r_3 ===\ntime: 2026-11-02T00:00:00Z\n\n"
        res = t.ingest_text(week1)
        self.assertEqual((res.added, res.duplicates, res.invalid), (2, 1, 1))
        # r_2 again in the next file is a duplicate; r_3 arrives complete and is accepted.
        res = t.ingest_text(report_text("r_2", npe) + report_text("r_3", npe))
        self.assertEqual((res.added, res.duplicates, res.invalid), (1, 1, 0))

    def test_cumulative_stats_and_anonymous_users(self):
        t = tracker()
        npe = trace("java.lang.NullPointerException", "com.example.notes.A.b(A.kt:1)")
        t.ingest_text(report_text("r_1", npe, user="u_1", time="2026-11-02T10:00:00Z", release="1.0.0")
                      + report_text("r_2", npe, user=None, time="2026-11-01T10:00:00Z", release="1.0.0"))
        t.ingest_text(report_text("r_3", npe, user="u_1", time="2026-11-09T10:00:00Z", release="1.1.0")
                      + report_text("r_4", npe, user="u_2", time="2026-11-08T10:00:00Z", release="1.1.0"))
        [v] = build_issue_views(t.store)
        self.assertEqual(v.reports, 4)
        self.assertEqual(v.users, 2)            # the anonymous report adds no user
        self.assertEqual(v.first_time, "2026-11-01T10:00:00Z")
        self.assertEqual(v.last_time, "2026-11-09T10:00:00Z")
        self.assertEqual(v.releases, ["1.0.0", "1.1.0"])
        self.assertEqual(v.status, "ongoing")

    def test_same_file_twice_is_all_duplicates(self):
        t = tracker()
        path = os.path.join(FIXTURES, "example-week2.txt")
        t.ingest_file(path)
        res = t.ingest_file(path)
        self.assertEqual((res.added, res.duplicates), (0, 2))
        self.assertEqual(res.already_processed_as, 1)

    def test_state_survives_restart_and_reset_clears_it(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, "state.db")
            s1 = Store(db)
            Tracker(s1).ingest_file(os.path.join(FIXTURES, "example-week1.txt"))
            id_before = s1.report("r_01")["issue_id"]
            s1.close()
            s2 = Store(db)
            res = Tracker(s2).ingest_file(os.path.join(FIXTURES, "example-week2.txt"))
            self.assertEqual(res.seq, 2)
            self.assertEqual(s2.report("r_02")["issue_id"], id_before)
            s2.reset()
            self.assertEqual(s2.files(), [])
            self.assertIsNone(s2.report("r_01"))
            s2.close()

    def test_issue_ids_are_reproducible_after_reset(self):
        t = tracker()
        t.ingest_file(os.path.join(FIXTURES, "example-week2.txt"))
        first = issue_of(t, "r_03")
        t.store.reset()
        t.ingest_file(os.path.join(FIXTURES, "example-week3.txt"))
        self.assertEqual(issue_of(t, "r_04"), first)


class RenameTest(unittest.TestCase):
    def test_extracted_method_in_new_release_keeps_issue(self):
        t = tracker()
        t.ingest_text(report_text("r_1", OLD, release="1.9.0"))
        res = t.ingest_text(report_text("r_2", EXTRACTED, release="2.0.0"))
        self.assertEqual(issue_of(t, "r_1"), issue_of(t, "r_2"))
        self.assertEqual(len(res.renames), 1)
        self.assertEqual(res.new_issues, [])

    def test_renamed_class_and_method_keeps_issue(self):
        t = tracker()
        t.ingest_text(report_text("r_1", DRAFT_OLD, release="4.2.0"))
        t.ingest_text(report_text("r_2", DRAFT_RENAMED, release="4.3.0"))
        self.assertEqual(issue_of(t, "r_1"), issue_of(t, "r_2"))

    def test_rename_detected_within_one_file_regardless_of_order(self):
        t = tracker()
        t.ingest_text(report_text("r_2", DRAFT_RENAMED, release="4.3.0") + report_text("r_1", DRAFT_OLD, release="4.2.0"))
        self.assertEqual(issue_of(t, "r_1"), issue_of(t, "r_2"))

    def test_same_release_means_different_code_paths(self):
        t = tracker()
        t.ingest_text(report_text("r_1", OLD, release="2.0.0") + report_text("r_2", EXTRACTED, release="2.0.0"))
        self.assertNotEqual(issue_of(t, "r_1"), issue_of(t, "r_2"))

    def test_old_path_still_live_in_new_release_blocks_merge(self):
        t = tracker()
        t.ingest_text(report_text("r_1", OLD, release="1.9.0"))
        t.ingest_text(report_text("r_2", OLD, release="2.0.0") + report_text("r_3", EXTRACTED, release="2.0.0"))
        self.assertNotEqual(issue_of(t, "r_1"), issue_of(t, "r_3"))

    def test_different_message_is_not_a_rename(self):
        t = tracker()
        t.ingest_text(report_text("r_1", OLD, release="1.9.0"))
        other = EXTRACTED.replace("Author.getName()", "Mood.getLabel()")
        t.ingest_text(report_text("r_2", other, release="2.0.0"))
        self.assertNotEqual(issue_of(t, "r_1"), issue_of(t, "r_2"))

    def test_same_message_elsewhere_is_not_a_rename(self):
        font = "android.content.res.Resources$NotFoundException: Font resource ID #0x7f090003 could not be retrieved."
        a = trace(font, "com.example.notes.ui.theme.Typography.load(Typography.kt:36)",
                  "com.example.notes.MainActivity.onCreate(MainActivity.kt:51)")
        b = trace(font.replace("0003", "0012"), "com.example.notes.export.PdfExporter.loadFonts(PdfExporter.kt:59)",
                  "com.example.notes.export.PdfExporter.export(PdfExporter.kt:44)")
        t = tracker()
        t.ingest_text(report_text("r_1", a, release="4.2.0"))
        t.ingest_text(report_text("r_2", b, release="4.4.0"))
        self.assertNotEqual(issue_of(t, "r_1"), issue_of(t, "r_2"))

    def test_type_change_is_not_a_rename(self):
        frames = ("com.example.notes.sync.SyncWorker.mergeRemote(SyncWorker.kt:150)",
                  "com.example.notes.sync.SyncWorker.doWork(SyncWorker.kt:64)")
        t = tracker()
        t.ingest_text(report_text("r_1", trace("java.lang.NullPointerException", *frames), release="4.2.0"))
        t.ingest_text(report_text("r_2", trace("java.lang.IllegalArgumentException: Required value was null.", *frames),
                                  release="4.3.0"))
        self.assertNotEqual(issue_of(t, "r_1"), issue_of(t, "r_2"))

    def test_helpers(self):
        self.assertGreater(release_tuple("4.10.0"), release_tuple("4.9.1"))
        self.assertEqual(release_tuple("v2.1.0 (345)"), (2, 1, 0, 345))
        self.assertIsNone(release_tuple("beta"))
        self.assertEqual(frame_overlap(("A.x", "B.y"), ("A.x", "B.y", "C.z")), 1.0)
        self.assertEqual(frame_overlap(("A.x",), ("A.y",)), 0.5)
        self.assertEqual(frame_overlap(("A.x",), ("B.y",)), 0.0)


if __name__ == "__main__":
    unittest.main()
