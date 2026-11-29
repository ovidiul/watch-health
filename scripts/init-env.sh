#!/bin/sh
# Create .env (settings) and .secrets/ (InfluxDB operator token and admin passwords, Grafana admin
# password) with random values and your time zone. Never overwrites. Secrets are not printed and
# never go into .env or container environments: compose mounts them as files.
set -eu
cd "$(dirname "$0")/.."
rand() { openssl rand -hex "$1" 2>/dev/null || head -c "$1" /dev/urandom | od -An -tx1 | tr -d ' \n'; }
umask 077
mkdir -p .secrets
for s in influx-admin-password:16 influx-admin-token:32 grafana-admin-password:12; do
  f=.secrets/${s%%:*}
  [ -s "$f" ] || rand "${s##*:}" | tr -d "\n" > "$f"
  chmod 0644 "$f"   # bind-mounted into containers running as other users; .secrets/ itself stays 0700
done
chmod 0700 .secrets
if [ -e .env ]; then echo ".env already exists; left it alone (secrets in .secrets/ checked)"; exit 0; fi
tz=${TZ:-}
if [ -z "$tz" ] && [ -L /etc/localtime ]; then tz=$(readlink /etc/localtime | sed 's|.*/zoneinfo/||'); fi
if [ -z "$tz" ] && [ -r /etc/timezone ]; then tz=$(cat /etc/timezone); fi
sed -e "s|^WATCH_HEALTH_TZ=.*|WATCH_HEALTH_TZ=${tz}|" .env.example > .env
echo "Wrote .env and .secrets/ (0700). Time zone: ${tz:-not detected, set WATCH_HEALTH_TZ in .env}."
echo "Grafana: user admin, password in .secrets/grafana-admin-password"
