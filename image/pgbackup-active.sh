#!/bin/sh
# Whether this PostgreSQL is the slot that serves, for a service with two slots (an active one
# and a standby, as Sustenaut/auth's two-slot deploy runs them): exit 0 when it is, 1 when it
# is not. PGBACKUP_SLOT names this instance's slot and PGBACKUP_ACTIVE_FILE is a file that holds
# the active slot's name (a mounted ConfigMap key, so a switch changes it with no restart). With
# neither set there is one instance, and it is always active. A file that can't be read, or
# only one of the two set, is not active: a standby must never write the active slot's archive.
if [ -z "${PGBACKUP_SLOT:-}" ] && [ -z "${PGBACKUP_ACTIVE_FILE:-}" ]; then
  exit 0
fi
[ -n "${PGBACKUP_SLOT:-}" ] && [ -n "${PGBACKUP_ACTIVE_FILE:-}" ] || exit 1
active=$(tr -d '[:space:]' < "$PGBACKUP_ACTIVE_FILE" 2>/dev/null) || exit 1
[ "$active" = "$PGBACKUP_SLOT" ]
