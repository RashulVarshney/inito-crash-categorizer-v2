# crashcat: crash report categoriser

A command-line tool that reads weekly crash-report files and groups their reports into **issues** (one per underlying bug). It tracks each issue across files with a stable ID and a status (`new` / `ongoing` / `back` / `quiet`), and lists issues by how many people they are hurting right now.

- Pure Python standard library. No dependencies to install.
- State is kept in a SQLite file, so it survives restarts. `crashcat reset` clears it.
- The design decisions and the evidence behind them are in [DESIGN.md](DESIGN.md).

## 1. Install

You need **Python 3.9 or newer**. Check with `python3 --version`.

```bash
git clone <this-repo-url> crashcat
cd crashcat
```

There is nothing to build. Run the tool as `python3 -m crashcat ...` from the repository root.
To get a `crashcat` command instead, install it (optional): `python3 -m pip install .`

Put the sample data in `data/`:

```bash
mkdir -p data
curl -L -o /tmp/sample-data.zip https://raw.githubusercontent.com/Inito-Team/hiring-assignments/main/crash-report-categoriser/sample-data.zip
unzip -j -o /tmp/sample-data.zip '*.txt' -d data/
ls data/   # labelled-sample.txt  reports-week1.txt ... reports-week4.txt
```

## 2. Run on the weekly files, in order

```bash
python3 -m crashcat reset                          # start from scratch
python3 -m crashcat ingest data/reports-week1.txt  # summary + ranked issue list
python3 -m crashcat ingest data/reports-week2.txt
python3 -m crashcat ingest data/reports-week3.txt
python3 -m crashcat ingest data/reports-week4.txt
```

Each `ingest` prints:

1. **The file processing summary:** reports added to issues, duplicates, invalid reports (with reasons), new issues, and any reports matched to an existing issue because the code was moved or renamed.
2. **The issue list, most important first.** For each issue it shows: ID, status, impact, people affected in this file (`NOW U`), cumulative reports and users, first and last report time, releases, and title.

You can pass several files to one command (`ingest week1 week2 ...`). They are processed in the order given, and the output appears after each one. Use `--top N` to show only the top N issues.

### Look at issues and reports

```bash
python3 -m crashcat issues                 # the ranked list again (filter: --status back, --top 10)
python3 -m crashcat show 1                 # details of the issue ranked #1 (or: show ISS-46E96E, show 46E9)
python3 -m crashcat reports ISS-46E96E     # every report in that issue (--limit/--offset to page)
python3 -m crashcat report r_b4463dbc      # one report with its full stack trace
python3 -m crashcat files                  # files processed so far, with their counts
python3 -m crashcat reset                  # forget everything
```

`show` gives the full details: status, cumulative report and user counts, first and last report, every release, the files the issue appeared in, the signatures that map reports to it (including any picked up after a rename), and an example stack trace from the most recent report.

### State

The state lives in `.crashcat/state.db` under the current directory. You can point it elsewhere with `--db PATH` (before the sub-command) or `CRASHCAT_DB=PATH`. Each file is processed in a single transaction, so an interrupted run never leaves a half-processed file behind.

### Measure grouping quality

```bash
python3 -m crashcat evaluate data/labelled-sample.txt   # pairwise and B-cubed precision/recall against issue_id labels
python3 scripts/ablation.py data/labelled-sample.txt    # what each grouping rule contributes
python3 scripts/rename_sim.py                           # identity under simulated renames, and false-merge check
```

`evaluate` does not touch the saved state.

`sh scripts/demo.sh` runs a short walk-through, pausing between steps. It processes two weekly files, shows one issue in detail with its reports, then adds week 3, where an issue comes `back`. The screen recording follows this script.

## 3. Tests

```bash
python3 -m unittest discover -s tests -t tests
```

The 66 tests run in about 5 seconds. They cover:

- the parser's validity rules and tolerance of messy input;
- which differences do and do not change a report's issue;
- statuses, run on the README's four-week example;
- duplicates across files, cumulative stats, restart and reset;
- rename matching, ranking, and the CLI end to end.

They also check the claims in DESIGN.md against the real labelled sample, which is kept in `tests/fixtures/`.

## 4. Project layout

| Path | What it does |
| --- | --- |
| `crashcat/parser.py` | Splits a file into reports, validates them, and parses stack traces into a cause chain. It never raises on bad input. |
| `crashcat/signature.py` | Reduces a report to its issue signature: root cause, blame frame, message shape. |
| `crashcat/grouping.py` | Streams a file into the store, assigns reports to issues, and does rename matching across releases. |
| `crashcat/store.py` | SQLite schema and queries. |
| `crashcat/issues.py` | Cumulative stats, statuses, and the importance ranking. |
| `crashcat/cli.py`, `render.py` | The command-line interface. |
| `crashcat/evaluate.py` | Pairwise and B-cubed scoring against labels. |
| `scripts/` | The experiments quoted in DESIGN.md, and the demo walk-through. |
| `tests/` | Unit and end-to-end tests, plus fixtures. |

## 5. Environment used

- OS: Zorin OS 18.2 (Ubuntu 24.04 based), Linux kernel 7.0, x86-64.
- Python 3.12.3. The test suite also passes on Python 3.9 (`python:3.9-slim` Docker image).
- It should run unchanged on macOS and Windows: replace `python3` with `py` on Windows.

## 6. How I used AI

I built this with Claude Code (Anthropic's coding agent) as a pair programmer. It read the brief and studied the dataset with me: it summarised the labelled issues, listed the exception types and crash locations per release, and found the renames in 4.3.0. It then drafted the implementation, the tests, the experiment scripts and these documents.

I directed the design and checked every decision against the data. Examples: choosing an explainable exact signature over similarity clustering; the release-ordering rule for renames; treating an exception-type change as a new issue; counting people rather than reports.

Several fixes came from tests written to challenge the design rather than to confirm it:

- The perturbation tests showed that messages were truncated before normalisation, so a longer package name could change an issue.
- An early version of the rename matcher merged two different null-pointer errors. The pairwise false-merge test caught it.

## 7. Assumptions

- **Validity.** A report needs a `=== report <id> ===` header with a non-empty ID, and `time`, `release`, `device` and `crashed`. It also needs a stack trace with at least one frame. Further rules:
  - `time` must parse as ISO-8601 (a date alone is accepted) or as a Unix epoch. Values like `yesterday` or a truncated `2026-11-` are invalid.
  - `crashed` must be yes/no (or true/false, 1/0).
  - `release` may be any non-empty text.
  - `user` values of empty, `-` or `null` mean no user.
- **Duplicates.** A report is a duplicate if its ID was already accepted as a *valid* report, earlier in the same file or in an earlier file. In the sample data, truncated copies of a report appear before a complete re-send with the same ID. The invalid copy is counted as invalid, and the complete one is accepted.
- **Processing the same file twice** is allowed. Every report is then a duplicate, and the tool warns that the file was already processed. It still counts as a new file for statuses, so every issue becomes `quiet`.
- **Statuses** refer to the order in which files are processed, not to the timestamps inside them.
- **"Right now"** means the most recently processed file.
- **People.** A user ID is a person. Reports without a user ID add one person per distinct device among them in that file. Cumulative `USERS` counts only user IDs, as the brief requires.
- **App versus library code.** Frames from the Android/Java/Kotlin platform and from common libraries (OkHttp, Moshi, Glide, Google, ...) are treated as library code, and everything else as app code. The list is in `crashcat/signature.py`.
- **Releases** are ordered numerically (`4.10.0` > `4.9.1`). Rename matching needs releases that can be compared this way. Without them it simply never merges.
- **Exception type.** A change of exception type at the same location is a different issue. For example, `SyncWorker.mergeRemote` throws a `NullPointerException` up to 4.2.0 and an `IllegalArgumentException: Required value was null.` from 4.3.0. See DESIGN.md §3.
