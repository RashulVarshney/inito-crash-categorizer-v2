# cRashulcat: crash report categoriser

A crashing app sends thousands of reports a week, but most of them come from a few dozen bugs. This tool reads those weekly report files and boils them down to one entry per bug (an **issue**), ranked by how many people it's hurting right now.

It also remembers what it has already seen. Feed it week 1, then week 2, and it tells you which bugs are `new`, which are still `ongoing`, which came `back` after a quiet week, and which have gone `quiet`. Every issue keeps the same ID the whole time, even when a new release moves or renames the code it crashes in.

It's plain Python with no dependencies, and it keeps its state in a small SQLite file, so you can close it and pick up where you left off. If you want the reasoning behind the design, it's all in [DESIGN.md](DESIGN.md).

## Getting started

All you need is Python 3.9 or newer. There's nothing to install or build.

```bash
git clone https://github.com/RashulVarshney/inito-crash-categorizer-v2.git crashcat
cd crashcat
```

The sample data isn't in the repo (it's about 54 MB), so download it into `data/`:

```bash
mkdir -p data
curl -L -o /tmp/sample-data.zip https://raw.githubusercontent.com/Inito-Team/hiring-assignments/main/crash-report-categoriser/sample-data.zip
unzip -j -o /tmp/sample-data.zip '*.txt' -d data/
ls data/   # labelled-sample.txt  reports-week1.txt ... reports-week4.txt
```

## Running it on the weekly files

Start from a clean slate, then feed the weeks in one at a time:

```bash
python3 -m crashcat reset
python3 -m crashcat ingest data/reports-week1.txt
python3 -m crashcat ingest data/reports-week2.txt
python3 -m crashcat ingest data/reports-week3.txt
python3 -m crashcat ingest data/reports-week4.txt
```

After each file you'll see two things.

First, a short summary of the file: how many reports were added to issues, how many were duplicates, and how many were invalid (with the reason, like a missing device or a truncated report). If a new release moved some code and its reports were matched back to an existing issue, it says so here too.

Then the issue list, most important first. Each row shows the issue's ID, status, impact score, how many people it hit in this file (`NOW U`), total reports and users so far, when it was first and last seen, which releases it affects, and a title.

You can also pass several files at once (`ingest week1 week2 ...`); they're processed in the order you give them. Add `--top 10` if the full list is too long.

### Digging into an issue

```bash
python3 -m crashcat issues                 # show the ranked list again (try --status back or --top 10)
python3 -m crashcat show 1                 # everything about the #1 issue (an ID like ISS-46E96E works too)
python3 -m crashcat reports ISS-46E96E     # every report in that issue (--limit and --offset to page)
python3 -m crashcat report r_b4463dbc      # one report with its full stack trace
python3 -m crashcat files                  # which files have been processed so far
python3 -m crashcat reset                  # forget everything and start over
```

`show` is where the detail lives. It gives you the status, the totals, the first and last report, every release, which files the issue showed up in, an example stack trace from the most recent report, and the signatures used to match reports to the issue. If code was renamed along the way, you'll see both the old and the new location listed there.

### Where the state lives

Everything is saved in `.crashcat/state.db` in the folder you run it from. To keep it somewhere else, use `--db PATH` (before the command) or set `CRASHCAT_DB=PATH`. Each file is processed in a single transaction, so if a run gets interrupted, you never end up with half a file in the state.

### Checking how well it groups

The sample includes 500 reports labelled with their real issue, so you can check the grouping directly:

```bash
python3 -m crashcat evaluate data/labelled-sample.txt   # precision and recall against the labels
python3 scripts/ablation.py data/labelled-sample.txt    # what each grouping rule adds
python3 scripts/rename_sim.py                           # do issues keep their ID when code is renamed?
```

None of these touch your saved state.

For a quick tour, `sh scripts/demo.sh` processes two weeks, opens one issue and its reports, then adds week 3, where an issue comes `back`. It pauses between steps. The screen recording follows this script.

## Tests

```bash
python3 -m unittest discover -s tests -t tests
```

There are 66 tests, and they take about 5 seconds. They cover:

- how messy input is parsed;
- which differences between reports should and shouldn't split an issue;
- the four-week status example from the assignment;
- duplicates, restarts and reset;
- rename matching, ranking, and the CLI end to end.

A few of them run against the real labelled sample (kept in `tests/fixtures/`), to back up the numbers in DESIGN.md.

## How the code is organised

| File | What it does |
| --- | --- |
| `crashcat/parser.py` | Splits a file into reports, checks they're valid, and reads the stack traces. Bad input never crashes it. |
| `crashcat/signature.py` | Works out a report's "fingerprint": the root error, where it happened, and the shape of the message. |
| `crashcat/grouping.py` | Puts reports into issues, and spots code that was moved or renamed in a new release. |
| `crashcat/store.py` | The SQLite storage. |
| `crashcat/issues.py` | Totals, statuses and the ranking. |
| `crashcat/cli.py`, `render.py` | The command line. |
| `crashcat/evaluate.py` | Scores the grouping against labels. |
| `scripts/` | The experiments quoted in DESIGN.md, plus the demo. |
| `tests/` | Tests and fixtures. |

## My setup

I built and ran this on Zorin OS 18.2 (based on Ubuntu 24.04) with Python 3.12.3. I also ran the tests on Python 3.9 in Docker, and they pass there too. Nothing here is Linux-specific, so it should work the same on macOS or Windows (on Windows, use `py` instead of `python3`).

## How I used AI

I built this with Claude Code as a pair programmer. It read the brief and studied the dataset with me, summarised the labelled issues, listed the exception types and crash locations per release, and found the renames in 4.3.0. 

I directed the design and checked every decision against the data. Eg: choosing an explainable exact signature over similarity clustering; the release-ordering rule for renames; treating an exception-type change as a new issue; counting people rather than reports.

Several fixes came from tests written to challenge the design rather than to confirm it:

- The perturbation tests showed that messages were truncated before normalisation, so a longer package name could change an issue.
- An early version of the rename matcher merged two different null-pointer errors. The pairwise false-merge test caught it.

## Assumptions I made

The brief left a few things open, so here's how I read them.

**What counts as a valid report.** It needs the `=== report <id> ===` header with an actual ID, plus `time`, `release`, `device`, `crashed` and a stack trace with at least one frame. I was strict where the data was clearly broken and lenient where it wasn't:

- A time has to be a real timestamp. ISO dates (even a date alone) and Unix epochs are fine; `yesterday` or a cut-off `2026-11-` are not.
- `crashed` can be yes/no, true/false or 1/0.
- `release` can be any text, as long as it isn't empty.
- A `user` of empty, `-` or `null` means no user.

**Duplicates.** A report is a duplicate only if a *valid* report with the same ID was already accepted, in this file or an earlier one. This matters because the sample data has truncated reports that get re-sent in full later. I count the broken copy as invalid and accept the complete one.

**Feeding the same file twice.** That's allowed: every report comes back as a duplicate, and you get a warning. It still counts as a new file, though, so every issue goes `quiet`.

**Status and "right now".** Statuses follow the order you process files in, not the timestamps inside them. "Right now" means the latest file.

**Counting people.** A user ID is a person. For reports without one, I count one person per distinct device, so one anonymous phone stuck in a crash loop doesn't look like dozens of people. The cumulative `USERS` column counts only real user IDs, as the brief asks.

**App code versus library code.** Frames from Android, Java and Kotlin, and from well-known libraries (OkHttp, Moshi, Glide, Google and so on), are treated as library code. Everything else is the app. The list is in `crashcat/signature.py` if you need to extend it.

**Releases** are compared as numbers, so `4.10.0` comes after `4.9.1`. Spotting renamed code depends on this. If releases can't be compared, the tool just won't merge across them.

**A different error is a different issue.** If the exception type changes at the same spot, I treat it as a new bug. The main example is `SyncWorker.mergeRemote`: it throws a `NullPointerException` up to 4.2.0, then `IllegalArgumentException: Required value was null.` from 4.3.0. That was a judgement call, explained in DESIGN.md §3.
