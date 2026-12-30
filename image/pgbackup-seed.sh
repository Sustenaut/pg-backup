#!/bin/sh
# Copy one PostgreSQL database into another instance, whole, for a service with two slots (an
# active one and a standby, as Sustenaut/auth's two-slot switch seeds its standby from the frozen
# active slot). Run in a Job beside both instances:
#
#   pgbackup-seed copy     the database SEED_DATABASE from SEED_FROM to SEED_TO. It first refuses
#                          when SEED_TO is the slot that serves: SEED_TO_SLOT names SEED_TO's slot
#                          and PGBACKUP_ACTIVE_FILE (the mounted ConfigMap key wal-push-active reads)
#                          the serving one, and a file that can't be read refuses too. It waits for
#                          SEED_TO (SEED_WAIT seconds, default 300), refuses when anyone is connected
#                          to SEED_DATABASE there after SEED_QUIET seconds (default 60; a standby with its
#                          application at 0 has no one),
#                          drops and makes the database again, so nothing is left from its earlier
#                          life, then pg_dump -Fc into pg_restore. The tables named in SEED_EMPTY
#                          (spaces between) are restored empty (pg_dump --exclude-table-data): rows
#                          that belong to the instance copied from, not to the data (Keycloak's
#                          jgroups_ping lists its live cluster peers). It reads back that each is
#                          empty.
#   pgbackup-seed report   runs SEED_REPORT (one SQL query, one value) on SEED_TO's database and
#                          prints it as "report: VALUE" (the switch reads Keycloak's migration model).
#
# Both instances take PGUSER and PGPASSWORD (the same account, as a copy has the same owner); PGPORT
# defaults to 5432. Prints each step as "step: ..." and ends with one "verdict: ..." line: "seeded"
# or "reported" first when it worked. Prints no password and no row. Exits 0 done, 1 failed, 2 usage.
set -u

say() { printf '%s\n' "$*"; }
fail() { say "verdict: not $1: $2"; exit 1; }

mode=${1:-}
case "$mode" in
  copy|report) ;;
  *) say "usage: pgbackup-seed copy|report" >&2; exit 2 ;;
esac
for name in SEED_TO SEED_DATABASE PGUSER PGPASSWORD; do
  eval "value=\${$name:-}"
  [ -n "$value" ] || { say "$name is not set" >&2; exit 2; }
done
db=$SEED_DATABASE
case "$db" in
  *[!A-Za-z0-9_]*) say "SEED_DATABASE must be a plain name" >&2; exit 2 ;;
esac

if [ "$mode" = report ]; then
  [ -n "${SEED_REPORT:-}" ] || { say "SEED_REPORT is not set" >&2; exit 2; }
  value=$(psql -h "$SEED_TO" -d "$db" -X -A -t -v ON_ERROR_STOP=1 -c "$SEED_REPORT" 2>/dev/null) \
    || fail reported "the query on $SEED_TO failed"
  say "report: $(printf '%s' "$value" | head -n 1)"
  say "verdict: reported"
  exit 0
fi

[ -n "${SEED_FROM:-}" ] || { say "SEED_FROM is not set" >&2; exit 2; }
[ "$SEED_FROM" != "$SEED_TO" ] || { say "SEED_FROM and SEED_TO are the same instance" >&2; exit 2; }
for table in ${SEED_EMPTY:-}; do
  case "$table" in
    *[!A-Za-z0-9_]*) say "SEED_EMPTY holds $table, not a plain table name" >&2; exit 2 ;;
  esac
done
[ -n "${SEED_TO_SLOT:-}" ] && [ -n "${PGBACKUP_ACTIVE_FILE:-}" ] \
  || { say "SEED_TO_SLOT and PGBACKUP_ACTIVE_FILE name the target's slot and the serving one" >&2; exit 2; }
active=$(tr -d '[:space:]' < "$PGBACKUP_ACTIVE_FILE" 2>/dev/null) \
  || fail seeded "can't read the serving slot from $PGBACKUP_ACTIVE_FILE"
[ -n "$active" ] || fail seeded "$PGBACKUP_ACTIVE_FILE names no slot"
[ "$active" != "$SEED_TO_SLOT" ] || fail seeded "$SEED_TO is slot $SEED_TO_SLOT, which serves: a seed never writes it"
say "step: $SEED_TO is slot $SEED_TO_SLOT, slot $active serves"
wait=${SEED_WAIT:-300}
waited=0
until pg_isready -q -h "$SEED_TO" -d postgres; do
  [ "$waited" -lt "$wait" ] || fail seeded "$SEED_TO did not answer in $wait s"
  sleep 5
  waited=$((waited + 5))
done
say "step: $SEED_TO answers"

size=$(psql -h "$SEED_FROM" -d "$db" -X -A -t -v ON_ERROR_STOP=1 \
  -c "select pg_size_pretty(pg_database_size(current_database()))" 2>/dev/null) \
  || fail seeded "can't read $db on $SEED_FROM"
say "step: $db on $SEED_FROM is $size"

# A pod that is still ending (a scale to 0 reads done before it has gone) may hold connections
# for a moment: wait SEED_QUIET seconds (default 60) for them to close before refusing.
quiet=${SEED_QUIET:-60}
waited=0
while :; do
  others=$(psql -h "$SEED_TO" -d postgres -X -A -t -v ON_ERROR_STOP=1 \
    -c "select count(*) from pg_stat_activity where datname = '$db' and pid <> pg_backend_pid()" 2>/dev/null) \
    || fail seeded "can't read who is connected on $SEED_TO"
  [ "$others" != 0 ] || break
  [ "$waited" -lt "$quiet" ] \
    || fail seeded "$others connection(s) to $db on $SEED_TO after $quiet s: a standby has none, so nothing is dropped"
  sleep 5
  waited=$((waited + 5))
done
psql -h "$SEED_TO" -d postgres -X -q -v ON_ERROR_STOP=1 \
  -c "drop database if exists \"$db\"" -c "create database \"$db\"" >/dev/null 2>&1 \
  || fail seeded "can't make $db again on $SEED_TO"
say "step: $db made again on $SEED_TO"

# pipefail is not POSIX: each side's status is kept by hand.
exclude=""
for table in ${SEED_EMPTY:-}; do
  exclude="$exclude --exclude-table-data=*.$table"
done
# pipefail is not POSIX: each side's status is kept by hand.
# shellcheck disable=SC2086 # $exclude is a list of plain words, checked above
status=$( { { pg_dump -h "$SEED_FROM" -d "$db" -Fc $exclude 2>/dev/null; echo "dump=$?" >&3; } \
  | { pg_restore -h "$SEED_TO" -d "$db" --exit-on-error 2>/dev/null; echo "restore=$?" >&3; }; } 3>&1 )
case "$status" in
  *dump=0*restore=0*|*restore=0*dump=0*) ;;
  *) fail seeded "pg_dump from $SEED_FROM into pg_restore on $SEED_TO failed ($(echo $status))" ;;
esac
say "step: $db copied from $SEED_FROM"

for table in ${SEED_EMPTY:-}; do
  found=$(psql -h "$SEED_TO" -d "$db" -X -A -t -v ON_ERROR_STOP=1 -c "select to_regclass('$table') is not null" 2>/dev/null) \
    || fail seeded "can't look for $table on $SEED_TO"
  if [ "$found" != t ]; then
    say "step: $table is not there"
    continue
  fi
  rows=$(psql -h "$SEED_TO" -d "$db" -X -A -t -v ON_ERROR_STOP=1 -c "select count(*) from $table" 2>/dev/null) \
    || fail seeded "can't count $table on $SEED_TO"
  [ "$rows" = 0 ] || fail seeded "$table on $SEED_TO holds $rows row(s) after the restore"
  say "step: $table restored empty"
done
say "verdict: seeded $db on $SEED_TO from $SEED_FROM ($size)"
