#!/bin/sh
# One-shot (docker compose service `influx-init`): with the InfluxDB operator token, create
#   - a write-only token for the sync container      -> /out/sync/token
#   - a read-only token for Grafana's datasource     -> /out/grafana/token
# both scoped to the one bucket. The operator token itself goes to neither service.
set -eu
H=http://influxdb:8086
ADMIN=$(cat /run/secrets/influx_admin_token)
for _ in $(seq 1 60); do influx ping --host "$H" >/dev/null 2>&1 && break; sleep 2; done
if [ -s /out/sync/token ] && [ -s /out/grafana/token ]; then echo "tokens already exist"; exit 0; fi
BID=$(influx bucket list --host "$H" --token "$ADMIN" --org "$INFLUX_ORG" --name "$INFLUX_BUCKET" --hide-headers | awk '{print $1}')
[ -n "$BID" ] || { echo "bucket $INFLUX_BUCKET not found" >&2; exit 1; }
token() { sed -n 's/.*"token": *"\([^"]*\)".*/\1/p'; }
umask 077
influx auth create --host "$H" --token "$ADMIN" --org "$INFLUX_ORG" --json \
  --description "watch-health sync (write ${INFLUX_BUCKET})" --write-bucket "$BID" | token > /out/sync/token
influx auth create --host "$H" --token "$ADMIN" --org "$INFLUX_ORG" --json \
  --description "watch-health grafana (read ${INFLUX_BUCKET})" --read-bucket "$BID" | token > /out/grafana/token
# readable by the consuming container's user (sync runs as uid 1000, Grafana as 472)
chown 1000 /out/sync/token && chown 472 /out/grafana/token
chmod 0400 /out/sync/token /out/grafana/token
[ -s /out/sync/token ] && [ -s /out/grafana/token ] && echo "created bucket-scoped tokens"
