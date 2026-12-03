#!/usr/bin/env bash
# Makes sure MariaDB has exactly what the bot needs, using the DB_* settings in .env:
# the database, the bot's user (for both localhost and 127.0.0.1), its privileges, and all tables.
# Safe to run any number of times; it only adds or fixes, never deletes data.
#
# Usage (from anywhere):  sudo /opt/bot/BelanShiBot/scripts/setup-database.sh
#        For the tests:   sudo /opt/bot/BelanShiBot/scripts/setup-database.sh --test
#                         (a separate belan_shi_test database and user; .env isn't needed or used)
set -euo pipefail

TEST_MODE=false
[ "${1:-}" = "--test" ] && TEST_MODE=true

cd "$(dirname "$(readlink -f "$0")")/.."

if [ "$(id -u)" -ne 0 ]; then
    echo "Run me with sudo: I log in to MariaDB as root to create the database and user." >&2
    exit 1
fi
if [ "$TEST_MODE" = false ] && [ ! -f .env ]; then
    echo "No .env found in $(pwd). Copy .env.example to .env and fill it in first." >&2
    exit 1
fi

# Read KEY=value from .env (last one wins), without executing the file
env_value() {
    grep -E "^$1=" .env | tail -n 1 | cut -d= -f2- | sed -e 's/\r$//' -e 's/^"\(.*\)"$/\1/' -e "s/^'\(.*\)'$/\1/"
}
if [ "$TEST_MODE" = true ]; then
    # Must match tests/_testenv.py
    DB_HOST=127.0.0.1 DB_USER=belan_shi_test DB_PASSWORD=belan_shi_test DB_NAME=belan_shi_test
else
    DB_HOST="$(env_value DB_HOST)"
    DB_USER="$(env_value DB_USER)"
    DB_PASSWORD="$(env_value DB_PASSWORD)"
    DB_NAME="$(env_value DB_NAME)"
fi

for var in DB_HOST DB_USER DB_NAME; do
    if [ -z "${!var}" ]; then
        echo "$var is not set in .env" >&2
        exit 1
    fi
done
for var in DB_USER DB_NAME; do
    if ! [[ "${!var}" =~ ^[A-Za-z0-9_]+$ ]]; then
        echo "$var may only contain letters, digits and _ (got '${!var}')" >&2
        exit 1
    fi
done
case "$DB_HOST" in
    127.0.0.1|localhost|::1) ;;
    *)
        echo "DB_HOST is $DB_HOST: this script only sets up a MariaDB on this machine." >&2
        echo "For a database elsewhere, create the user and grants there (see docs/database-setup.md)." >&2
        exit 1
        ;;
esac

CLIENT="$(command -v mariadb || command -v mysql || true)"
if [ -z "$CLIENT" ]; then
    echo "The mariadb client isn't installed. Install MariaDB first: apt install mariadb-server" >&2
    exit 1
fi

# Escape the password for a SQL string literal: \ -> \\ and ' -> \'
SQL_PASSWORD="$(printf '%s' "$DB_PASSWORD" | sed -e 's/\\/\\\\/g' -e "s/'/\\\\'/g")"
GRANTS="SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, REFERENCES"

echo "==> Database '$DB_NAME' and user '$DB_USER' (localhost and 127.0.0.1)"
# MariaDB matches connections to 127.0.0.1 to the 'localhost' account too, so both get the same password.
"$CLIENT" <<SQL
CREATE DATABASE IF NOT EXISTS \`$DB_NAME\` CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER IF NOT EXISTS '$DB_USER'@'localhost' IDENTIFIED BY '$SQL_PASSWORD';
ALTER USER '$DB_USER'@'localhost' IDENTIFIED BY '$SQL_PASSWORD';
GRANT $GRANTS ON \`$DB_NAME\`.* TO '$DB_USER'@'localhost';
CREATE USER IF NOT EXISTS '$DB_USER'@'127.0.0.1' IDENTIFIED BY '$SQL_PASSWORD';
ALTER USER '$DB_USER'@'127.0.0.1' IDENTIFIED BY '$SQL_PASSWORD';
GRANT $GRANTS ON \`$DB_NAME\`.* TO '$DB_USER'@'127.0.0.1';
SQL
echo "    done"

echo "==> Tables (logging in as the bot, the same way the bot does at startup)"
PYTHON="venv/bin/python"
[ -x "$PYTHON" ] || PYTHON="python3"
if [ "$TEST_MODE" = true ]; then
    DB_HOST="$DB_HOST" DB_PORT=3306 DB_USER="$DB_USER" DB_PASSWORD="$DB_PASSWORD" DB_NAME="$DB_NAME" \
        "$PYTHON" scripts/check_db.py
    echo "==> Run the tests with: $PYTHON tests/run_all.py"
else
    "$PYTHON" scripts/check_db.py
fi
