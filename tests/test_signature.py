"""Which differences between two reports change the issue, and which don't."""
import unittest

from crashcat.signature import compute_signature, message_shape, message_template, normalize_symbol

from helpers import parse_one, report_text, trace


def key(t: str, **kw) -> str:
    return compute_signature(parse_one(report_text("r_1", t, **kw))).key


NPE_FEED = trace(
    "java.lang.NullPointerException: Attempt to invoke virtual method 'java.lang.String com.example.notes.Author.getName()' on a null object reference",
    "com.example.notes.feed.FeedAdapter.bindEntry(FeedAdapter.kt:88)",
    "com.example.notes.feed.FeedAdapter.onBindViewHolder(FeedAdapter.kt:61)",
    "androidx.recyclerview.widget.RecyclerView$Adapter.onBindViewHolder(RecyclerView.java:7267)",
)


class SameIssueTest(unittest.TestCase):
    """Variation that must NOT change the key."""

    def test_line_numbers_and_framework_frames(self):
        other = NPE_FEED.replace(":88)", ":97)").replace(":61)", ":70)").replace(":7267)", ":7301)")
        other += "\n\tat android.os.Looper.loop(Looper.java:289)"
        self.assertEqual(key(NPE_FEED), key(other))

    def test_package_move(self):
        moved = NPE_FEED.replace("com.example.notes.feed.FeedAdapter", "com.example.notes.ui.feed.FeedAdapter")
        self.assertEqual(key(NPE_FEED), key(moved))

    def test_lambda_index_shift(self):
        a = trace("java.lang.IllegalStateException: Draft 1 already committed",
                  "com.example.notes.EditorViewModel$onTextChanged$1.invokeSuspend(EditorViewModel.kt:96)")
        b = a.replace("$1.", "$2.").replace("Draft 1", "Draft 2")
        self.assertEqual(key(a), key(b))

    def test_values_inside_messages(self):
        base = "com.example.notes.EntryType.fromString(EntryType.kt:20)"
        samples = [
            "Unknown entry type: VIDEO", "Unknown entry type: CHECKLIST",
        ]
        self.assertEqual(*(key(trace(f"java.lang.IllegalArgumentException: {m}", base)) for m in samples))
        uuids = [
            "java.lang.IllegalStateException: Draft 99343e91-9568-fef2-82a1-b27c6eb7dd2d already committed",
            "java.lang.IllegalStateException: Draft 5c48b5a7-4424-a89b-f1da-3cc3b479e480 already committed",
        ]
        self.assertEqual(*(key(trace(m, base)) for m in uuids))
        tags = ['Key "tag-family" was already used.', 'Key "tag-work" was already used.']
        self.assertEqual(*(key(trace(f"java.lang.IllegalArgumentException: {m}", base)) for m in tags))
        paths = ["/files/attachments/bdd5824e-16f8-aa62-534d-b262f8824bc7.jpg: open failed",
                 "/files/attachments/5c48b5a7-4424-a89b-f1da-3cc3b479e480.m4a: open failed"]
        self.assertEqual(*(key(trace(f"java.io.FileNotFoundException: {m}", base)) for m in paths))

    def test_wrapping(self):
        bare = trace("java.lang.IllegalArgumentException: Unknown entry type: VIDEO",
                     "com.example.notes.EntryType.fromString(EntryType.kt:20)",
                     "com.example.notes.EntryActivity.onCreate(EntryActivity.kt:40)")
        wrapped = trace(
            "java.lang.RuntimeException: Unable to start activity ComponentInfo{com.example.notes/EntryActivity}",
            "android.app.ActivityThread.performLaunchActivity(ActivityThread.java:3)",
            causes=[("java.lang.IllegalArgumentException: Unknown entry type: DRAWING",
                     ["com.example.notes.EntryType.fromString(EntryType.kt:22)",
                      "com.example.notes.EntryActivity.onCreate(EntryActivity.kt:41)"])],
        )
        self.assertEqual(key(bare), key(wrapped))

    def test_root_cause_without_frames_uses_wrapper_frames(self):
        a = trace("java.lang.RuntimeException: Sync failed for 3 entries",
                  "com.example.notes.sync.SyncWorker.doWork(SyncWorker.kt:41)",
                  causes=[("java.net.SocketException: Socket closed", [])])
        b = a.replace("3 entries", "12 entries").replace(":41", ":58")
        self.assertEqual(key(a), key(b))
        self.assertIn("SocketException|SyncWorker.doWork", key(a))

    def test_generated_code_is_looked_past(self):
        insert = trace("android.database.sqlite.SQLiteDatabaseLockedException: database is locked (code 5 SQLITE_BUSY)",
                       "com.example.notes.data.EntryDao_Impl.insert(EntryDao_Impl.java:90)",
                       "com.example.notes.data.EntryRepository.save(EntryRepository.kt:30)")
        update = insert.replace("EntryDao_Impl.insert", "EntryDao_Impl.update")
        self.assertEqual(key(insert), key(update))

    def test_callers_below_the_crash_point_do_not_matter(self):
        a = trace("java.util.ConcurrentModificationException",
                  "com.example.notes.data.EntryCache.prune(EntryCache.kt:12)",
                  "com.example.notes.feed.FeedViewModel$refresh$1.invokeSuspend(FeedViewModel.kt:40)")
        b = trace("java.util.ConcurrentModificationException",
                  "com.example.notes.data.EntryCache.prune(EntryCache.kt:12)",
                  "com.example.notes.data.EntryCache.put(EntryCache.kt:30)",
                  "com.example.notes.sync.SyncWorker.applyRemote(SyncWorker.kt:80)")
        self.assertEqual(key(a), key(b))

    def test_out_of_memory_is_grouped_by_class(self):
        msg = "java.lang.OutOfMemoryError: Failed to allocate a 36725862 byte allocation with 5568190 free bytes"
        sites = ["readAll", "scale", "decode"]
        keys = {key(trace(msg, f"com.example.notes.image.ImageLoader.{m}(ImageLoader.kt:1)")) for m in sites}
        self.assertEqual(len(keys), 1)


class DifferentIssueTest(unittest.TestCase):
    """Differences that MUST change the key."""

    def test_accessor_frame_does_not_hide_the_caller(self):
        def lateinit(caller):
            return trace("kotlin.UninitializedPropertyAccessException: lateinit property binding has not been initialized",
                         "com.example.notes.ui.BaseFragment.getBinding(BaseFragment.kt:22)",
                         f"com.example.notes.{caller}(X.kt:5)")
        self.assertNotEqual(key(lateinit("ProfileFragment.onDestroyView")), key(lateinit("SearchFragment.onResume")))

    def test_exception_factory_frame_is_looked_past(self):
        t = trace("com.example.notes.net.ApiException: HTTP 500 for GET https://api.example.com/v1/me",
                  "com.example.notes.net.ApiException$Companion.from(ApiException.kt:19)",
                  "com.example.notes.net.ApiClient.check(ApiClient.kt:40)")
        self.assertIn("|ApiClient.check|", key(t))

    def test_same_place_different_exception_type(self):
        frames = ("com.example.notes.ReminderScheduler.schedule(ReminderScheduler.kt:54)",)
        self.assertNotEqual(key(trace("java.lang.SecurityException: needs SCHEDULE_EXACT_ALARM", *frames)),
                            key(trace("java.lang.IllegalArgumentException: Required value was null.", *frames)))

    def test_same_exception_different_place(self):
        a = trace("android.content.res.Resources$NotFoundException: Font resource ID #0x7f090003 could not be retrieved.",
                  "androidx.core.content.res.ResourcesCompat.loadFont(ResourcesCompat.java:568)",
                  "com.example.notes.ui.theme.Typography.load(Typography.kt:36)")
        b = a.replace("ui.theme.Typography.load(Typography", "export.PdfExporter.loadFonts(PdfExporter")
        self.assertNotEqual(key(a), key(b))

    def test_message_structure_splits_same_place(self):
        f = "com.example.notes.util.Dates.parseInstant(Dates.kt:12)"
        iso = trace("java.time.format.DateTimeParseException: Text '2026-11-01T11:33:29' could not be parsed at index 19", f)
        dmy = trace("java.time.format.DateTimeParseException: Text '01/11/2026' could not be parsed at index 0", f)
        self.assertNotEqual(key(iso), key(dmy))
        g = "com.example.notes.net.ApiClient.check(ApiClient.kt:40)"
        me = trace("com.example.notes.net.ApiException: HTTP 500 for GET https://api.example.com/v1/me", g)
        entries = trace("com.example.notes.net.ApiException: HTTP 503 for GET https://api.example.com/v1/entries?since=1700&cursor=ab12", g)
        self.assertNotEqual(key(me), key(entries))

    def test_framework_only_traces_use_framework_location(self):
        a = trace("java.lang.IndexOutOfBoundsException: Inconsistency detected.",
                  "androidx.recyclerview.widget.RecyclerView$Recycler.validateViewHolderForOffsetPosition(RecyclerView.java:6156)")
        b = trace("android.os.TransactionTooLargeException: data parcel size 1048 bytes",
                  "android.os.BinderProxy.transactNative(Native Method)")
        self.assertNotEqual(key(a), key(b))
        self.assertIn("RecyclerView$Recycler.validateViewHolderForOffsetPosition", key(a))


class NormalisationTest(unittest.TestCase):
    def test_normalize_symbol(self):
        self.assertEqual(normalize_symbol("com.a.b.Foo$bar$1.invokeSuspend"), "Foo$bar$*.invokeSuspend")
        self.assertEqual(normalize_symbol("com.a.TagListKt$TagList$1$1.invoke"), "TagListKt$TagList$*$*.invoke")
        self.assertEqual(normalize_symbol("com.a.Foo.onViewCreated$lambda$3"), "Foo.onViewCreated")
        self.assertEqual(normalize_symbol("com.a.Foo.save$default"), "Foo.save")

    def test_template_and_shape(self):
        self.assertEqual(message_template("Draft 99343e91-9568-fef2-82a1-b27c6eb7dd2d already committed"),
                         "Draft <*> already committed")
        self.assertEqual(message_template("length=4; index=4"), "length=<*>; index=<*>")
        self.assertEqual(message_shape("Unknown entry type: VIDEO"), message_shape("Unknown entry type: VOICE NOTE"))
        self.assertNotEqual(message_shape("Text '01/11/2026' x"), message_shape("Text '2026-11-01T11:33:29' x"))


if __name__ == "__main__":
    unittest.main()
