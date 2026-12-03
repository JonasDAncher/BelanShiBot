#!/usr/bin/env bash
# Sets up everything the bot needs on a Debian/Ubuntu server and starts it:
#   1. system packages (Python, MariaDB)     4. the database (scripts/setup-database.sh)
#   2. the Python environment (venv)         5. the belanshibot service (starts at boot)
#   3. .env (asks for the bot token once)
#
# Fresh server:   git clone https://github.com/JonasDAncher/BelanShiBot.git && sudo BelanShiBot/scripts/install.sh
# Update:         git pull && sudo scripts/install.sh
#
# Safe to run any number of times: it only adds what's missing, keeps an existing .env and never deletes data.
# Without questions: sudo DISCORD_TOKEN=... ADMIN_USER_ID=... scripts/install.sh
set -euo pipefail

cd "$(dirname "$(readlink -f "$0")")/.."
ROOT="$(pwd)"
SERVICE=belanshibot
step() { echo; echo "==> $*"; }
fail() { echo "ERROR: $*" >&2; exit 1; }

[ "$(id -u)" -eq 0 ] || fail "Run me with sudo: I install packages and set up the database and service."
command -v apt-get >/dev/null || fail "This script needs a Debian/Ubuntu server (apt-get not found)."

# The service runs as whoever owns the project folder (root if it's root's)
OWNER="$(stat -c %U "$ROOT")"

# ---------- 1. System packages ----------
step "System packages (Python, MariaDB)"
export DEBIAN_FRONTEND=noninteractive
MISSING=()
for pkg in python3 python3-venv python3-pip mariadb-server; do
    dpkg -s "$pkg" >/dev/null 2>&1 || MISSING+=("$pkg")
done
if [ ${#MISSING[@]} -gt 0 ]; then
    echo "    installing: ${MISSING[*]}"
    apt-get update -qq
    apt-get install -y -qq "${MISSING[@]}" >/dev/null
else
    echo "    already installed"
fi
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' \
    || fail "Python 3.10 or newer is needed (this server has $(python3 --version))."

HAS_SYSTEMD=false
[ -d /run/systemd/system ] && HAS_SYSTEMD=true
if [ "$HAS_SYSTEMD" = true ]; then
    systemctl enable --now mariadb >/dev/null 2>&1 || systemctl enable --now mysql >/dev/null
elif ! mariadb -e "SELECT 1" >/dev/null 2>&1; then
    echo "    (no systemd: starting MariaDB directly)"
    mkdir -p /run/mysqld && chown mysql:mysql /run/mysqld
    (setsid mariadbd --user=mysql >/var/log/mariadbd.log 2>&1 &)
fi
for _ in $(seq 1 30); do mariadb -e "SELECT 1" >/dev/null 2>&1 && break; sleep 1; done
mariadb -e "SELECT 1" >/dev/null 2>&1 || fail "MariaDB isn't running. Check: systemctl status mariadb"
echo "    MariaDB is running"

# ---------- 2. Python environment ----------
step "Python environment (venv) and the bot's packages"
[ -x venv/bin/python ] || python3 -m venv venv
venv/bin/pip install -q --upgrade pip
venv/bin/pip install -q -r requirements.txt
echo "    done"

# ---------- 3. .env ----------
step "Settings (.env)"
# Set KEY=value in .env (replacing an existing line), without shell-quoting surprises
set_env() {
    venv/bin/python - "$1" "$2" <<'PY'
import sys, pathlib
key, value = sys.argv[1], sys.argv[2]
path = pathlib.Path(".env")
lines = path.read_text().splitlines() if path.exists() else []
for i, line in enumerate(lines):
    if line.startswith(f"{key}=") or line.startswith(f"#{key}="):
        lines[i] = f"{key}={value}"
        break
else:
    lines.append(f"{key}={value}")
path.write_text("\n".join(lines) + "\n")
PY
}
env_value() { [ -f .env ] && grep -E "^$1=" .env | tail -n 1 | cut -d= -f2- || true; }

if [ ! -f .env ]; then
    cp .env.example .env
    set_env DB_PASSWORD "$(venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(24))')"
    echo "    created .env with a generated database password"
fi
TOKEN="$(env_value DISCORD_TOKEN)"
if [ -z "$TOKEN" ] || [ "$TOKEN" = "your-bot-token-here" ]; then
    if [ -z "${DISCORD_TOKEN:-}" ]; then
        [ -t 0 ] || fail "No bot token. Run with: sudo DISCORD_TOKEN=... scripts/install.sh"
        read -rsp "    Discord bot token (Developer Portal > Bot > Reset Token): " DISCORD_TOKEN; echo
    fi
    [ -n "$DISCORD_TOKEN" ] || fail "The bot token can't be empty."
    set_env DISCORD_TOKEN "$DISCORD_TOKEN"
    echo "    bot token saved"
fi
if [ -z "$(env_value ADMIN_USER_ID)" ]; then
    if [ -z "${ADMIN_USER_ID:-}" ] && [ -t 0 ]; then
        read -rp "    Your Discord user ID for problem DMs (optional, Enter to skip): " ADMIN_USER_ID
    fi
    if [ -n "${ADMIN_USER_ID:-}" ]; then
        [[ "$ADMIN_USER_ID" =~ ^[0-9]+$ ]] || fail "ADMIN_USER_ID must be a number."
        set_env ADMIN_USER_ID "$ADMIN_USER_ID"
        echo "    admin user ID saved"
    fi
fi
if [ "$(env_value DB_PASSWORD)" = "change-me" ]; then
    set_env DB_PASSWORD "$(venv/bin/python -c 'import secrets; print(secrets.token_urlsafe(24))')"
    echo "    replaced the example database password with a generated one"
fi
chmod 600 .env
echo "    .env is ready (only its owner can read it)"

# ---------- 4. Database ----------
step "Database"
scripts/setup-database.sh | sed 's/^/    /'

# The bot writes bot.log and runs from venv/: make sure the service user owns what we created as root
chown -R "$OWNER": venv .env
[ -e bot.log ] && chown "$OWNER": bot.log*

# ---------- 5. Service ----------
step "Service ($SERVICE)"
if [ "$HAS_SYSTEMD" = true ]; then
    cat > "/etc/systemd/system/$SERVICE.service" <<UNIT
[Unit]
Description=Belan Shi Discord bot
After=network-online.target mariadb.service
Wants=network-online.target
Requires=mariadb.service

[Service]
User=$OWNER
WorkingDirectory=$ROOT
ExecStart=$ROOT/venv/bin/python bot.py
Restart=on-failure
RestartSec=30

[Install]
WantedBy=multi-user.target
UNIT
    systemctl daemon-reload
    systemctl enable "$SERVICE" >/dev/null 2>&1
    systemctl restart "$SERVICE"
    sleep 3
    if systemctl is-active --quiet "$SERVICE"; then
        echo "    running (starts by itself at boot, restarts if it crashes)"
    else
        fail "The service didn't start. See: journalctl -u $SERVICE -n 50"
    fi
    echo
    echo "All set. Log: tail -f $ROOT/bot.log   Status: systemctl status $SERVICE"
else
    echo "    no systemd on this machine, so no service was installed"
    echo
    echo "All set. Start the bot with: cd $ROOT && venv/bin/python bot.py"
fi
