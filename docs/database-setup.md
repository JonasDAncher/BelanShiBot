# Database (MariaDB)

The bot keeps raids and `/key` groups in MariaDB. Without it the bot still runs: `/raid` is off and `/key` groups
live in memory (lost on restart). Running without a database, or losing it while running, DMs `ADMIN_USER_ID`.

## Setup

`scripts/install.sh` does all of this for you (see the README). To do only the database part:

1. Fill in the `DB_*` lines in `.env`:
   ```ini
   DB_HOST=127.0.0.1
   DB_PORT=3306
   DB_USER=belan_shi
   DB_PASSWORD=<strong-password>
   DB_NAME=belan_shi
   ```
2. Run the setup script (needs MariaDB 10.3+ on the same machine):
   ```bash
   sudo /opt/bot/BelanShiBot/scripts/setup-database.sh
   ```
   It creates or repairs the database, the user and its privileges, and all tables, then logs in as the bot to
   check them. It never deletes data and is safe to run any number of times, e.g. after an update or to repair
   a wrong password.

The bot also creates and updates its tables at every start.

## Good to know

- **Privileges:** `SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, REFERENCES` on the bot's database only.
- **`localhost` and `127.0.0.1`:** MariaDB treats connections to `127.0.0.1` as `localhost`, so the script sets up
  the user for both with the same password.
- **Database on another machine:** the script refuses. Create the user there with the privileges above, for the
  address the bot connects from.
- **Tables:** `guild_settings`, `raid_events`, `raid_signups` (raids), `key_groups`, `key_signups`, `key_flex`
  (`/key`) and `events`, `event_signups`, `event_settings` (`/event`). Times are stored in UTC, so MariaDB's time zone doesn't matter.
- **Backup:** `mariadb-dump --single-transaction belan_shi`. Losing it means losing the raids, current sign-ups and
  open `/key` groups, nothing else.
