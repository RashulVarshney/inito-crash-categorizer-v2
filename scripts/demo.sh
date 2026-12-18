#!/usr/bin/env sh
# Walk-through for the screen recording: two weekly files, then one issue in detail.
# Usage: sh scripts/demo.sh   (expects the sample files in data/)
set -e
pause() { printf '\n--- press Enter to continue ---'; read -r _; clear; }

python3 -m crashcat reset
pause
python3 -m crashcat ingest data/reports-week1.txt
pause
python3 -m crashcat ingest data/reports-week2.txt
pause
python3 -m crashcat show 1
pause
python3 -m crashcat reports 1 --limit 15
pause
python3 -m crashcat ingest --top 15 data/reports-week3.txt
pause
python3 -m crashcat issues --status back
