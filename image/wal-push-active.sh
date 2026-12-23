#!/bin/sh
# PostgreSQL's archive_command for a service with two slots: `wal-push-active %p`. The active
# slot pushes the segment with WAL-G. A standby fails instead of pretending, so PostgreSQL keeps
# the segment in pg_wal and pushes it once this slot becomes active (pgbackup-active).
if pgbackup-active; then
  exec wal-g wal-push "$1"
fi
echo "wal-push-active: slot ${PGBACKUP_SLOT:-?} is standby, keeping $1 until it is active" >&2
exit 1
