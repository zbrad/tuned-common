#!/bin/bash
# tools/rule_file_scan.sh: wrapper kept for existing callers; the tool is now rule_file_scan.py
# (Python, 2026-12-03, so it also runs on Windows). Usage and behaviour: see that file.
exec python3 "$(dirname "${BASH_SOURCE[0]}")/rule_file_scan.py" "$@"
