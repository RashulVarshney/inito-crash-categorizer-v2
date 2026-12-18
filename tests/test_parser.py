import unittest

from crashcat.parser import InvalidBlock, Report, parse_lines

from helpers import parse_one, report_text, trace

NPE = trace("java.lang.NullPointerException", "com.example.notes.Editor.save(Editor.kt:10)")


def parse_all(text: str):
    return list(parse_lines(text.splitlines()))


class ValidityTest(unittest.TestCase):
    def test_complete_report_is_valid(self):
        r = parse_one(report_text("r_1", NPE))
        self.assertEqual(r.id, "r_1")
        self.assertEqual(r.release, "1.0.0")
        self.assertTrue(r.crashed)
        self.assertEqual(r.root.type, "java.lang.NullPointerException")
        self.assertEqual(r.root.frames[0].line, 10)

    def test_user_is_optional(self):
        r = parse_one(report_text("r_1", NPE, user=None))
        self.assertIsNone(r.user)
        for placeholder in ("", "-", "null"):
            self.assertIsNone(parse_one(report_text("r_1", NPE, user=placeholder)).user)

    def test_each_required_field_is_required(self):
        full = report_text("r_1", NPE)
        for field in ("time", "release", "device", "crashed"):
            text = "\n".join(l for l in full.splitlines() if not l.startswith(field + ":"))
            [item] = parse_all(text)
            self.assertIsInstance(item, InvalidBlock, field)
            self.assertIn(field, item.reason)

    def test_missing_id_is_invalid(self):
        for header in ("=== report ===", "=== report  ==="):
            text = report_text("X", NPE).replace("=== report X ===", header)
            [item] = parse_all(text)
            self.assertIsInstance(item, InvalidBlock)

    def test_missing_stack_trace_is_invalid(self):
        [item] = parse_all(report_text("r_1", ""))
        self.assertIsInstance(item, InvalidBlock)
        self.assertIn("stack trace", item.reason)

    def test_exception_line_without_frames_is_invalid(self):
        [item] = parse_all(report_text("r_1", "java.io.IOException: closed"))
        self.assertIsInstance(item, InvalidBlock)

    def test_garbage_time_is_invalid_but_iso_variants_are_fine(self):
        for bad in ("yesterday", "20", "2026-11-", "2026-11-0"):
            [item] = parse_all(report_text("r_1", NPE, time=bad))
            self.assertIsInstance(item, InvalidBlock, bad)
        for good in ("2026-11-02T09:00:00Z", "2026-11-02T09:00:00+05:30", "2026-11-02 09:00:00",
                     "2026-11-02T09:00:00.123Z", "2026-11-02", "1793610000"):
            self.assertIsInstance(parse_all(report_text("r_1", NPE, time=good))[0], Report, good)

    def test_offset_times_are_normalised_to_utc(self):
        r = parse_one(report_text("r_1", NPE, time="2026-11-02T09:00:00+05:30"))
        self.assertEqual(r.time.strftime("%Y-%m-%dT%H:%M"), "2026-11-02T03:30")

    def test_bad_crashed_value_is_invalid(self):
        [item] = parse_all(report_text("r_1", NPE, crashed="maybe"))
        self.assertIsInstance(item, InvalidBlock)
        self.assertFalse(parse_one(report_text("r_1", NPE, crashed="no")).crashed)
        self.assertTrue(parse_one(report_text("r_1", NPE, crashed="TRUE")).crashed)

    def test_truncated_report_followed_by_next_header(self):
        text = "=== report r_1 ===\ntime: 2026-11-04T16:10:23Z\nrelease: \n\n" + report_text("r_2", NPE)
        items = parse_all(text)
        self.assertIsInstance(items[0], InvalidBlock)
        self.assertIsInstance(items[1], Report)

    def test_text_before_first_header_is_ignored(self):
        items = parse_all("garbage\nmore garbage\n" + report_text("r_1", NPE))
        self.assertEqual(len(items), 1)


class FormatToleranceTest(unittest.TestCase):
    def test_crlf_bom_spaces_and_case(self):
        text = report_text("r_1", NPE).replace("\t", "    ").replace("time:", "Time:")
        text = "﻿" + text.replace("\n", "\r\n")
        items = list(parse_lines(text.lstrip("﻿").splitlines(keepends=True)))
        self.assertIsInstance(items[0], Report)
        self.assertEqual(items[0].root.frames[0].symbol, "com.example.notes.Editor.save")

    def test_no_blank_line_between_header_and_trace(self):
        text = report_text("r_1", NPE).replace("crashed: yes\n\n", "crashed: yes\n")
        self.assertIsInstance(parse_all(text)[0], Report)

    def test_multiline_message_is_kept_with_its_exception(self):
        t = ("com.example.notes.net.ApiException: HTTP 500 for GET https://api/x\n"
             '{"error":"internal"}\n'
             "\tat com.example.notes.net.Api.check(Api.kt:3)")
        r = parse_one(report_text("r_1", t))
        self.assertEqual(r.root.message, 'HTTP 500 for GET https://api/x\n{"error":"internal"}')
        self.assertEqual(len(r.root.frames), 1)

    def test_cause_chain_and_suppressed_blocks(self):
        t = "\n".join([
            "java.lang.RuntimeException: Unable to start activity",
            "\tat android.app.ActivityThread.performLaunchActivity(ActivityThread.java:3)",
            "\tSuppressed: java.io.IOException: write failed",
            "\t\tat libcore.io.IoBridge.write(IoBridge.java:651)",
            "\t\t... 7 more",
            "\tCaused by: java.lang.IllegalStateException: nested in suppressed",
            "\t\t... 3 more",
            "Caused by: java.lang.IllegalArgumentException: Unknown entry type: VIDEO",
            "\tat com.example.notes.EntryType.fromString(EntryType.kt:20)",
            "\t... 12 more",
        ])
        r = parse_one(report_text("r_1", t))
        self.assertEqual([x.simple_type for x in r.chain], ["RuntimeException", "IllegalArgumentException"])
        self.assertEqual(r.root.message, "Unknown entry type: VIDEO")

    def test_fatal_exception_prefix(self):
        t = "Fatal Exception: java.lang.IllegalStateException: boom\n\tat com.example.notes.A.b(A.kt:1)"
        r = parse_one(report_text("r_1", t))
        self.assertEqual(r.root.type, "java.lang.IllegalStateException")
        self.assertEqual(r.root.message, "boom")

    def test_non_jvm_frames(self):
        dart = "Null check operator used on a null value\n#0      NoteView.build (package:notes/note_view.dart:42:7)"
        self.assertEqual(parse_one(report_text("r_1", dart)).root.frames[0].symbol, "NoteView.build")
        ios = "NSInvalidArgumentException: bad\n3   Notes    0x0000000102a4 -[NoteVC save:] + 120"
        self.assertEqual(parse_one(report_text("r_1", ios)).root.frames[0].symbol, "Notes.-[NoteVC save:]")
        py = 'ValueError: bad\n  File "notes/editor.py", line 12, in save'
        self.assertEqual(parse_one(report_text("r_1", py)).root.frames[0].symbol, "notes.editor.save")

    def test_frames_without_line_numbers(self):
        t = trace("java.lang.Error: x", "com.example.notes.A.b(A.kt)", "java.lang.reflect.Method.invoke(Native Method)")
        r = parse_one(report_text("r_1", t))
        self.assertIsNone(r.root.frames[0].line)
        self.assertIsNone(r.root.frames[1].file)

    def test_random_garbage_never_raises(self):
        import random
        rnd = random.Random(7)
        alphabet = "=== report\n:at()\t.$abcXYZ019 Caused by: Suppressed: ...more{}\"'#"
        for _ in range(300):
            blob = "".join(rnd.choice(alphabet) for _ in range(rnd.randint(0, 400)))
            list(parse_lines(("=== report r_x ===\n" + blob).splitlines()))


if __name__ == "__main__":
    unittest.main()
