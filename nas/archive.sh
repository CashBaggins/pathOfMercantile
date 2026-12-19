#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
umask 077
dc() { docker compose -f compose.yaml "$@"; }
sql() { dc exec -T db psql -X -v ON_ERROR_STOP=1 -U mercantile -d mercantile "$@"; }

status() {
  sql -c 'SELECT league,source,count(*) FROM archive GROUP BY 1,2 ORDER BY 1,2;' \
      -c 'SELECT imported_at, received, inserted FROM archive_packets ORDER BY imported_at DESC LIMIT 3;' \
      -c 'SELECT league,recorded_at,event,scan_id,priced,held,round(total_div,4) AS div,round(total_ex,2) AS ex
          FROM wealth_events ORDER BY recorded_at DESC LIMIT 3;'
}

load_packets() (
  shopt -s nullglob
  files=(inbox/*.csv.gz)
  if ((${#files[@]}==0)); then echo "No staged history packets" >&2; exit 1; fi
  known=$(sql -Atc 'SELECT digest FROM archive_packets')
  work=$(mktemp -d)
  trap 'rm -f "$work/data.csv" "$work/data.gz"; rmdir "$work"' EXIT
  for file in "${files[@]}"; do
    name=${file##*/}
    digest=${name%.csv.gz}
    [[ $digest =~ ^[0-9a-f]{64}$ ]] || { echo "Unexpected packet name $name" >&2; exit 1; }
    if grep -Fxq "$digest" <<< "$known"; then continue; fi
    cp "$file" "$work/data.gz"
    echo "$digest  $work/data.gz" | sha256sum -c -
    gzip -dc "$work/data.gz" > "$work/data.csv"
    sql -c "BEGIN; SET LOCAL mercantile.digest = '$digest'; CREATE TEMP TABLE incoming (LIKE archive INCLUDING ALL);" \
        -c "\copy incoming FROM STDIN WITH (FORMAT csv, ENCODING 'UTF8')" \
        -c "$(cat import.sql)" < "$work/data.csv"
  done
)

backup() {
  mkdir -p backups
  file="backups/mercantile-$(date -u +%Y%m%dT%H%M%SZ)-$$.dump"
  dc exec -T db pg_dump -Fc -U mercantile mercantile > "$file.partial"
  test -s "$file.partial"
  dc exec -T db pg_restore -l < "$file.partial" > /dev/null
  mv "$file.partial" "$file"
  sha256sum "$file" > "$file.sha256"
  echo "$file"
}

check_restore() (
  sha256sum -c "$1.sha256"
  scratch="verify_$(openssl rand -hex 8)"
  dc exec -T db createdb -U mercantile -T template0 "$scratch"
  trap 'dc exec -T db dropdb -U mercantile "$scratch"' EXIT
  dc exec -T db pg_restore --exit-on-error -U mercantile -d "$scratch" < "$1"
  query="SELECT league,source,count(*) FROM archive GROUP BY 1,2 ORDER BY 1,2;
         SELECT count(*),sum(value_div) FROM wealth_positions;
         SELECT count(*),sum(net) FROM gold_events;
         SELECT count(*) FROM archive_packets;"
  first=$(sql -Atc "$query")
  second=$(dc exec -T db psql -X -v ON_ERROR_STOP=1 -U mercantile -d "$scratch" -Atc "$query")
  [[ "$first" == "$second" ]] || { echo "Restore mismatch. Check for a concurrent import." >&2; exit 1; }
  echo "Restore verified against the current archive."
)

case "${1:-}" in
  start|setup)
    if [[ ! -e .env ]]; then
      password=$(openssl rand -hex 32)
      (set -C; printf 'POSTGRES_PASSWORD=%s\n' "$password" > .env)
    fi
    dc config --quiet
    dc up -d --wait
    sql < 001_archive.sql
    sql < 002_history.sql
    if [[ "$1" == setup ]]; then
      load_packets
      status
      backup
      check_restore "$file"
    fi
    ;;
  import)
    load_packets
    ;;
  status) status ;;
  at)
    sql -v at_time="${2:?Supply ISO date and time with UTC offset}" -v league="${3:-Conquerors of Wraeclast}" <<'SQL'
SELECT * FROM wallet_at(:'league', :'at_time'::timestamptz);
SQL
    ;;
  backup) backup ;;
  verify) check_restore "${2:?Supply the latest backups/*.dump filename}" ;;
  *) echo "Use setup, start, import, status, at, backup or verify" >&2; exit 2 ;;
esac
