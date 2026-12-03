"""Run every test file and print a summary. Exit code 0 = everything passed.

    venv/bin/python tests/run_all.py            # all tests
    venv/bin/python tests/run_all.py key_rules  # only files whose name contains "key_rules"

Most tests need the test database: create it once with `sudo scripts/setup-database.sh --test`.
They never touch Discord; Discord objects are faked.
"""
import re
import subprocess
import sys
from pathlib import Path

TESTS = Path(__file__).resolve().parent
RUNS = [  # (label, file, arguments)
    ("key_rules", "key_rules.py", []),            # Flex rules, no database
    ("key_groups", "key_groups.py", []),
    ("smoke", "smoke.py", []),
    ("raid_options", "raid_options.py", []),
    ("raid_builder", "raid_builder.py", []),
    ("raid_in_progress", "raid_in_progress.py", []),
    ("raid_edit", "raid_edit.py", []),
    ("raid_redraw", "raid_redraw.py", []),
    ("raid_names", "raid_names.py", []),
    ("raid_end_roles", "raid_end_roles.py", []),
    ("key_groups_v2 (/keytest)", "key_groups_v2.py", []),
    ("raid_format_switch", "raid_format_switch.py", []),
    ("startup (database down)", "startup.py", ["nodb"]),
    ("startup", "startup.py", ["db"]),
]


def main() -> int:
    wanted = sys.argv[1:]
    failed = False
    for label, filename, args in RUNS:
        if wanted and not any(w in label for w in wanted):
            continue
        result = subprocess.run([sys.executable, str(TESTS / filename), *args],
                                capture_output=True, text=True, timeout=600)
        output = result.stdout + result.stderr
        summary = re.findall(r"^(\d+)/(\d+) passed$", output, re.MULTILINE)
        fails = [line for line in output.splitlines() if line.startswith("FAIL")]
        if summary:
            passed, total = map(int, summary[-1])
            ok = passed == total and not fails
            print(f"{'ok  ' if ok else 'FAIL'}  {label:<24} {passed}/{total}")
        else:
            ok = False
            print(f"FAIL  {label:<24} crashed (exit code {result.returncode})")
            fails = output.strip().splitlines()[-15:]
        for line in fails:
            print(f"        {line}")
        failed |= not ok
    print("\nAll tests passed." if not failed else "\nSome tests failed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
