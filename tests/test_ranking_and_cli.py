import contextlib
import io
import os
import tempfile
import unittest

from crashcat.cli import main
from crashcat.issues import build_issue_views

from helpers import FIXTURES, report_text, trace, tracker


def crash(rid, where, user, crashed="yes", device="Pixel 8 (Android 15)"):
    t = trace("java.lang.IllegalStateException: boom", f"com.example.notes.{where}(X.kt:1)")
    return report_text(rid, t, user=user, crashed=crashed, device=device)


class RankingTest(unittest.TestCase):
    def test_people_outrank_report_volume(self):
        t = tracker()
        loop = "".join(crash(f"r_loop{i}", "Widget.render", "u_1") for i in range(50))   # 1 person, 50 reports
        wide = "".join(crash(f"r_wide{i}", "Feed.bind", f"u_{i + 10}") for i in range(5))  # 5 people
        t.ingest_text(loop + wide)
        views = build_issue_views(t.store)
        self.assertIn("Feed.bind", views[0].title)
        self.assertEqual(views[0].impact, 5)
        self.assertEqual(views[1].reports, 50)

    def test_crashes_outrank_caught_errors(self):
        t = tracker()
        caught = "".join(crash(f"r_c{i}", "Sync.push", f"u_{i}", crashed="no") for i in range(8))
        crashes = "".join(crash(f"r_k{i}", "Feed.bind", f"u_{i + 100}") for i in range(3))
        t.ingest_text(caught + crashes)
        views = build_issue_views(t.store)
        self.assertIn("Feed.bind", views[0].title)
        self.assertEqual(views[1].impact, 8 * 0.25)

    def test_only_the_latest_file_counts_and_quiet_issues_sink(self):
        t = tracker()
        t.ingest_text("".join(crash(f"r_old{i}", "Old.path", f"u_{i}") for i in range(100)))
        t.ingest_text(crash("r_new", "New.path", "u_1"))
        views = build_issue_views(t.store)
        self.assertEqual([v.status for v in views], ["new", "quiet"])
        self.assertIn("New.path", views[0].title)

    def test_anonymous_reports_count_once_per_device(self):
        t = tracker()
        t.ingest_text("".join(crash(f"r_{i}", "A.b", None, device="Moto G54 (Android 13)") for i in range(10))
                      + crash("r_x", "A.b", None, device="Pixel 8 (Android 15)"))
        [v] = build_issue_views(t.store)
        self.assertEqual((v.reports, v.users, v.now_people), (11, 0, 2))


class CliTest(unittest.TestCase):
    def run_cli(self, *args) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = main(["--db", self.db, *args])
        self.assertEqual(code, 0, out.getvalue())
        return out.getvalue()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = os.path.join(self.tmp.name, "state.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_end_to_end(self):
        out = self.run_cli("ingest", os.path.join(FIXTURES, "example-week1.txt"), os.path.join(FIXTURES, "example-week2.txt"))
        self.assertIn("reports added to issues : 2", out)
        self.assertIn("duplicate reports       : 0", out)
        self.assertIn("ongoing", out)
        out = self.run_cli("issues")
        self.assertIn("IllegalArgumentException in MoodChart.drawAverage", out)
        self.assertIn("SocketTimeoutException in SyncClient.push", out)
        out = self.run_cli("show", "1")
        for field in ("status", "reports / users", "first report", "last report", "releases", "example stack trace"):
            self.assertIn(field, out)
        issue_id = out.split()[0]
        out = self.run_cli("reports", issue_id)
        self.assertIn("r_01", out)
        self.assertIn("r_02", out)
        self.assertIn("MoodChart.kt:102", self.run_cli("report", "r_01"))
        self.assertIn("#2", self.run_cli("files"))
        self.run_cli("reset")
        self.assertIn("No files processed", self.run_cli("issues"))

    def test_evaluate_command(self):
        out = self.run_cli("evaluate", os.path.join(FIXTURES, "labelled-sample.txt"))
        self.assertIn("F1=1.0000", out)


if __name__ == "__main__":
    unittest.main()
