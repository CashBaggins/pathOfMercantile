#!/usr/bin/env bash
set -euo pipefail
umask 077
release="$(cd -- "$(dirname -- "$0")" && pwd -P)"
jobs="$(cd "$release/../.." && pwd -P)"
root="$(dirname "$jobs")"
[[ "$jobs" == /volume1/python_projects/path-of-mercantile-archive/automation ]]
cd "$release"
exec 9>"$jobs/.install.lock"
flock -n 9 || { echo "Another install is active" >&2; exit 1; }
export JOB_UID JOB_GID ARCHIVE_DB
JOB_UID=$(id -u CashBaggins)
JOB_GID=$(id -g CashBaggins)
db() { (cd "$root"; docker compose -f compose.yaml "$@"); }
dc() { docker compose -p mercantile-jobs --env-file "$root/.env" -f compose.yaml "$@"; }
if [[ "$1" == disable ]]; then
  ARCHIVE_DB=unused
  dc stop
  exit
fi
[[ "$1" == install || "$1" == reviews || "$1" == prices || "$1" == markets ]]
container=$(db ps -q db)
[[ -n "$container" ]] || { echo "Start the existing archive database first" >&2; exit 1; }
ARCHIVE_DB=$(docker inspect --format '{{.Name}}' "$container" | cut -c2-)
activate_catalog() {
  cp config.json "$jobs/active.partial"
  chown "$JOB_UID:$JOB_GID" "$jobs/active.partial"
  chmod 600 "$jobs/active.partial"
  mv -f "$jobs/active.partial" "$jobs/active.json"
}
if [[ "$1" == prices ]]; then
  [[ -f "$jobs/active.json" && -d "$jobs/prices" && ! -L "$jobs/prices" ]]
  dc config --quiet
  dc build collector
  dc up -d --no-deps --wait --force-recreate collector
  activate_catalog
  dc ps collector
  exit
fi
db exec -T db psql -X -v ON_ERROR_STOP=1 -U mercantile -d mercantile \
    -c 'SELECT count(*) FROM archive_packets' -c 'SELECT * FROM wealth_positions LIMIT 0'
enable_reviews() {
  [[ -d "$jobs/results" && ! -L "$jobs/results" ]]
  db exec -T db psql -X -v ON_ERROR_STOP=1 -U mercantile -d mercantile < 004_reviews.sql
  printf '%s\n' '{"version":1}' > "$jobs/results/review-schema.partial"
  chown "$JOB_UID:$JOB_GID" "$jobs/results/review-schema.partial"
  chmod 600 "$jobs/results/review-schema.partial"
  mv -f "$jobs/results/review-schema.partial" "$jobs/results/review-schema.json"
}
if [[ "$1" == reviews ]]; then
  enable_reviews
  echo "Review schema ready. Desktop sync will submit staged revisions."
  exit
fi
for dir in markets prices desktop results backups; do
  [[ ! -L "$jobs/$dir" ]]
  if [[ "$1" == markets && "$dir" != markets ]]; then
    [[ -d "$jobs/$dir" ]]
    continue
  fi
  mkdir -p "$jobs/$dir"
  chown "$JOB_UID:$JOB_GID" "$jobs/$dir"
  chmod 700 "$jobs/$dir"
done
dc config --quiet
if [[ "$1" == markets ]]; then
  dc build markets maintenance
  db exec -T db psql -X -v ON_ERROR_STOP=1 -U mercantile -d mercantile < 005_markets.sql
  dc up -d --no-deps --wait --force-recreate markets maintenance
  dc ps markets maintenance
  exit
fi
dc build
db exec -T db psql -X -v ON_ERROR_STOP=1 -U mercantile -d mercantile < 003_reference.sql
db exec -T db psql -X -v ON_ERROR_STOP=1 -U mercantile -d mercantile < 005_markets.sql
enable_reviews
dc up -d --wait --force-recreate
dc ps
activate_catalog
echo "NAS workers started. Use python .\automation.py status on the desktop."
