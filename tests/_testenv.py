"""Imported first by every test: puts the project on the path and points the bot at the TEST database.

The tests empty the tables they use, so they refuse to run against any database whose name doesn't end in
"_test". Defaults match `sudo scripts/setup-database.sh --test`; override with TEST_DB_HOST, TEST_DB_PORT,
TEST_DB_USER, TEST_DB_PASSWORD and TEST_DB_NAME.
"""
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.append(str(ROOT / "tests"))  # After the project, so test files never shadow bot modules
os.chdir(ROOT)

TEST_DB = {
    "DB_HOST": os.getenv("TEST_DB_HOST", "127.0.0.1"),
    "DB_PORT": os.getenv("TEST_DB_PORT", "3306"),
    "DB_USER": os.getenv("TEST_DB_USER", "belan_shi_test"),
    "DB_PASSWORD": os.getenv("TEST_DB_PASSWORD", "belan_shi_test"),
    "DB_NAME": os.getenv("TEST_DB_NAME", "belan_shi_test"),
}
if not TEST_DB["DB_NAME"].endswith("_test"):
    sys.exit(f"Refusing to run: TEST_DB_NAME={TEST_DB['DB_NAME']!r} doesn't end in '_test' "
             "(the tests delete rows from the database they use).")
# Set before config.py reads .env; values already in the environment win over .env, so the
# bot's real database settings are never used here.
os.environ.update(TEST_DB)
os.environ.pop("ADMIN_USER_ID", None)
os.environ["SYNC_COMMANDS"] = "false"
os.environ["DEFAULT_TIMEZONE"] = "Europe/Copenhagen"  # What the tests expect, whatever .env says
