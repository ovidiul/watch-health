#!/bin/sh
# Create .env from .env.example with random InfluxDB/Grafana secrets and your time zone.
# Never overwrites an existing .env. Secrets are not printed.
set -eu
cd "$(dirname "$0")/.."
if [ -e .env ]; then echo ".env already exists; leaving it alone"; exit 0; fi
umask 077
rand() { openssl rand -hex "$1" 2>/dev/null || head -c "$1" /dev/urandom | od -An -tx1 | tr -d ' \n'; }
tz=${TZ:-}
if [ -z "$tz" ] && [ -L /etc/localtime ]; then tz=$(readlink /etc/localtime | sed 's|.*/zoneinfo/||'); fi
if [ -z "$tz" ] && [ -r /etc/timezone ]; then tz=$(cat /etc/timezone); fi
sed -e "s|^INFLUX_TOKEN=.*|INFLUX_TOKEN=$(rand 32)|" \
    -e "s|^INFLUX_ADMIN_PASSWORD=.*|INFLUX_ADMIN_PASSWORD=$(rand 16)|" \
    -e "s|^GRAFANA_ADMIN_PASSWORD=.*|GRAFANA_ADMIN_PASSWORD=$(rand 12)|" \
    -e "s|^GARMIN_TZ=.*|GARMIN_TZ=${tz}|" \
    .env.example > .env
echo "Wrote .env (mode 0600) with random secrets; time zone: ${tz:-not detected, set GARMIN_TZ in .env}."
echo "Grafana user is admin; the password is GRAFANA_ADMIN_PASSWORD in .env."
