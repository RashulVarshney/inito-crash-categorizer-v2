# DESIGN

Evidence below comes from the sample data and is reproducible with `crashcat evaluate`, `scripts/ablation.py`, `scripts/rename_sim.py` and the tests.

## 1. Same issue

**Chosen:** two reports are the same issue when their **signatures** are equal. A signature has three parts:

- **Root-cause type:** the deepest `Caused by:`. `Suppressed:` blocks are ignored, and so are wrappers like `Unable to start activity`, which vary.
- **Blame frame:** the first app frame that is not trivial. It skips platform and library frames, generated code (`EntryDao_Impl`, Dagger, `$$`), accessors (`getBinding`) and the exception's own factory (`ApiException$Companion.from`). The frame is kept without line number or package, with lambda indices wildcarded. If the root cause shows no app frames (`... 12 more`), the wrapper's frames are used. `OutOfMemoryError` is keyed by class, because the allocation that fails is incidental.
- **Message shape:** every word, number or ID becomes `a`. Values collapse (`VIDEO`/`CHECKLIST`, UUIDs, tag names), but a different message structure stays apart: a date failing as `'a:a:a'` versus `'a/a/a'`, or `/v1/me` versus `/v1/entries?since=&cursor=`.

**Rejected** (measured on 500 labelled reports, 37 issues):

| Grouping key | Issues | Pair P | Pair R | Pair F1 |
| --- | ---: | ---: | ---: | ---: |
| Whole stack, no line numbers | 85 | 1.000 | 0.692 | 0.818 |
| Outermost exception + top app frame | 35 | 0.922 | 0.872 | 0.896 |
| Root cause + top app frame | 37 | 0.940 | 0.872 | 0.905 |
| Root cause + top 2 app frames | 39 | 0.960 | 0.872 | 0.914 |
| Root cause + top frame + message text (numbers masked) | 57 | 0.978 | 0.845 | 0.906 |
| Root cause + first meaningful frame | 37 | 0.960 | 0.889 | 0.923 |
| … + OOM by class | 35 | 0.965 | 1.000 | 0.982 |
| … + message shape (**crashcat**) | 37 | **1.000** | **1.000** | **1.000** |

Each rule fixes a confusion seen in the data:

- **Callers vary within one issue.** `EntryRepository.save` is called from both the editor and sync, so whole-stack and top-2 keys split it.
- **An accessor hides the real caller.** `BaseFragment.getBinding` fails from both `ProfileFragment.onDestroyView` and `SearchFragment.onResume`, which are two different labelled issues.
- **Exact message text over-splits.** Tag names and locales vary inside one issue.

**Similarity clustering** (TF-IDF over frames plus a threshold) was rejected. The threshold would be tuned on only 37 issues, results depend on input order, and it cannot explain why two reports are together. An exact key is deterministic, and `crashcat show` lists the signatures behind each issue.

**Out-of-sample checks.** The rules were written while looking at this sample, so it is not an unbiased test. Two further checks:

- **Perturbation tests:** every variation the brief lists is applied to all 500 reports (line shifts, package moves, new message values, extra wrapping, spaces/CRLF). No report changes issue.
- **All four weeks:** 43 keys become 41 issues, and a manual review found no wrong splits or merges.

**Risks:** an unknown third-party library is treated as app code, and messages whose *variable* part contains punctuation (emails, paths of varying depth) can over-split.

## 2. Importance

**Chosen:** impact in the latest file = **people who crashed + 0.25 × people who only hit a caught error**. A person is a distinct user ID; reports without one add one person per distinct device. Issues absent from the latest file score 0 and sink below active ones, ordered by their impact when last seen.

**Rejected:**

- **Report count.** Crash loops dominate it. `MoodWidgetRenderer` sent 886 reports from 3 people in week 4: #2 by reports, #35 by impact.
- **Cumulative users.** These reward issues that have stopped. For example, the `ReminderScheduler` `SecurityException` has 294 users but is quiet.
- **One person per anonymous report.** The widget's 16 anonymous reports came from one device.
- **Treating caught errors like crashes.** The caught sync `SocketException` reaches 136 people, but the app keeps running. It ranks #21 instead of #14.
- **Trend/velocity.** Too noisy with weekly files.

**Evidence:** after week 4, the top four are all crashes that reach the most people: the `FeedAdapter` NPE (941 people), the `ImageLoader` OOM (613), the locked database (319) and `ExifReader` (311). `NOW U` is shown next to impact, so the order can be audited.

## 3. Identity

An issue's ID is `ISS-` plus a hash of its founding signature. It never changes and is the same after a reset. Every signature ever seen is stored with its issue, so later files resolve known keys by lookup. Normalisation already absorbs line shifts, package moves and lambda renumbering.

A rename produces a new key. It **joins an existing signature's issue** only when all of these hold:

1. **Same exception type.**
2. **Same message template.** Values, packages and the names of code in either stack are wildcarded, so a message that names the renamed method still matches.
3. **At least half of the top app frames overlap.** A frame counts as matching if it is the same frame, the same class with another method, or the same method in a similarly named class.
4. **Releases are disjoint.** The new key appears only in releases newer than every release of the old one. Two keys that appear in the same release are code paths running side by side, so they are never merged.

**Evidence:**

- In the sample data, 4.3.0 extracted `FeedAdapter.bindAuthor` out of `bindEntry` and renamed `DraftStore.autosave` to `DraftRepository.persistDraft`. Both kept their issue, and nothing else merged.
- Simulation (`rename_sim.py`, also a test): each labelled issue's crashing code was line-shifted, moved to another package, had its method renamed, had its class renamed, or had a method extracted in a new release. 37 of 37 issues kept their ID for every kind of change.
- Presenting each issue as a newer release of every other issue merged **0 of 1,332 pairs**. This includes the look-alike pairs: issues 09/10, 17/35, 20/34 and 30/32.

**Rejected:**

- **Message-only matching.** `Typography.load` and `PdfExporter.loadFonts` share the message `Font resource ID #… could not be retrieved.` but are different bugs.
- **Merging when the exception type changes.** In the labelled data, `ReminderScheduler.schedule` throwing two different types means two issues. So `SyncWorker.mergeRemote` (NPE up to 4.2, `Required value was null.` from 4.3) becomes one quiet issue plus one new issue. This is a judgement call.

**Limitation:** a rename that changes both the whole call path and the message appears as a new issue. A manual merge command would fix this.

## 4. Scale (×1000 ≈ 6 M reports, 14 GB per week)

**Measured:**

- Speed: 3,900 reports per second on one core.
- Memory: 76 MB peak. Ingestion streams batches of 5,000 and keeps one small record per signature key.
- Disk: about 3 KB per report.
- Rename matching: O(new keys × signatures of the same type), which is negligible.

**What breaks first is storage and the read path.**

- **Storage:** full traces for every report add about 18 GB to SQLite each week.
- **Reads:** every issue list recomputes `COUNT(DISTINCT user)` over all reports, which would take minutes.
- **Fix:** keep one example trace per signature, with the raw reports in compressed object storage. Maintain per-(issue, file) rollups at ingest, using HyperLogLog for distinct users.

**Next to break:**

- **Ingest time:** about 26 minutes per file on one core. Parsing and signatures can run in parallel (split the file at headers), because resolving keys only needs per-key summaries.
- **Single writer:** SQLite allows only one. Move to Postgres or ClickHouse, then add a Bloom filter in front of the duplicate-ID index.
