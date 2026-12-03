"""Log in to the database as the bot, create/update its tables (as the bot does at startup) and report.

Run from the project folder:  venv/bin/python scripts/check_db.py
Exit code 0 = the database is ready for the bot.
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402  (reads .env)

EXPECTED_TABLES = ("guild_settings", "raid_events", "raid_signups", "key_groups", "key_signups", "key_flex",
                   "events", "event_signups", "event_settings")


async def main() -> int:
    if not config.DB_ENABLED:
        print("    DB_HOST, DB_USER and DB_NAME must be set in .env")
        return 1
    from db import Database

    db = Database()
    try:
        await db.connect()
    except Exception as e:
        print(f"    Can't log in as {config.DB_USER}@{config.DB_HOST}:{config.DB_PORT}: {e}")
        return 1
    try:
        await db.init_schema()
        rows = await db.fetchall("SHOW TABLES")
        tables = {next(iter(row.values())) for row in rows}
        missing = [t for t in EXPECTED_TABLES if t not in tables]
        for table in EXPECTED_TABLES:
            if table in tables:
                count = (await db.fetchone(f"SELECT COUNT(*) AS n FROM `{table}`"))["n"]
                print(f"    ok  {table:<15} {count} row(s)")
        if missing:
            print(f"    Missing tables: {', '.join(missing)}")
            return 1
        print(f"==> The database is ready for the bot ({config.DB_USER}@{config.DB_HOST}/{config.DB_NAME})")
        return 0
    except Exception as e:
        print(f"    Logged in, but preparing the tables failed: {e}")
        return 1
    finally:
        await db.close()


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
