# pg-backup

A PostgreSQL database's backups on a k3s server, in two layers, and the tools to use them:

- **Every change:** PostgreSQL archives each finished write-ahead log segment with WAL-G, at
  least once a minute while anything changes, and a base backup is made each night. Both go to
  a Cloud Storage bucket, encrypted before they leave the server. Together they restore to any
  moment in the last 14 days.
- **Nightly:** the consumer's own `pg_dump` job, which needs neither WAL-G nor the PostgreSQL
  version. pg-backup runs it once more before it changes anything.

This repository holds the pieces a database needs, each released together:

| Piece | What it is |
|---|---|
| `image/` | `ghcr.io/sustenaut/pg-backup:X.Y.Z-pg16`: PostgreSQL 16.14 with WAL-G 3.0.9, CA certificates, and `walg-loop`, which takes the nightly base backup and prints a status line |
| `terraform/wal-archive/` | The bucket, its account (create and read only, plus deleting WAL-G's own upload chunks), a read-only restore account, and the lifecycle that deletes by age. Neither account has a key: Workload Identity lets the cluster's ServiceAccounts act as them |
| `src/pg_backup/` | `pg-backup`: restore to a moment into a scratch namespace, drill, put a restore back, and make the archive's encryption key |
| `consumer/pg-backup` | The script a consuming repository copies to `backups/pg-backup`, and sets to one release |

Nothing here knows which database it looks after. A consuming repository says so in
`backups/pg-backup.json`, which pg-backup checks against the schema its release ships
([`src/pg_backup/pg-backup.schema.json`](src/pg_backup/pg-backup.schema.json)) before it
touches the server, so a typo fails at once. [`examples/pg-backup.json`](examples/pg-backup.json)
is Sustenaut's sign-in database.

## Using it in a repository

1. **The bucket:** in the repository's Terraform:

   ```hcl
   module "wal" {
     source = "github.com/Sustenaut/pg-backup//terraform/wal-archive?ref=v0.1.0"

     project              = "sustenaut"
     region               = "europe-north1"
     bucket               = "sustenaut-auth-wal"
     prefix               = "keycloak"
     account_id           = "sustenaut-auth-wal"
     account_display_name = "Sustenaut auth WAL archive"
     account_description  = "WAL-G on the k3s server: archives the write-ahead log and nightly base backups."
     restore_account_id   = "sustenaut-auth-wal-read"
     role_id              = "walChunkDelete" # a custom role is the project's: one per archive
   }
   ```

   The organization forbids service account keys, so neither account has one. Workload
   Identity (Sustenaut/shared-infra's `infra/services-identity.tf`) lets the StatefulSet's
   ServiceAccount act as the archive's account, and a drill's scratch namespace's `postgres`
   act as the read-only restore account, which can never write into the live archive.

2. **The settings:** `backups/pg-backup.json` (the schema says what each one is), and
   `consumer/pg-backup` copied to `backups/pg-backup`, its `version=` set to the
   [latest release](https://github.com/Sustenaut/pg-backup/releases/latest). Check them with
   `./backups/pg-backup check`, which touches nothing.
3. **The key,** once: `./backups/pg-backup setup-secrets`, from the repository's root, which
   needs its `./pubsec` and `./with-secrets`, gcloud, and a Bitwarden access token with write
   access, asked for at a hidden prompt. It makes WAL-G's encryption key in Bitwarden and puts it
   in the cluster as the WAL Secret, `libsodium-key` alone. A key already in Bitwarden is not made
   again, so after a rebuild it only puts the Secret back. **Losing the encryption key makes the
   archive unreadable.**
4. **The pod:** PostgreSQL from the image, archiving, and `walg-loop` beside it:

   ```yaml
   serviceAccountName: postgres            # wal.serviceaccount, automountServiceAccountToken off
   volumes:
     - name: google-token                  # what the credential file trades for the account's access
       projected: {sources: [{serviceAccountToken: {audience: "//iam.googleapis.com/projects/…/workloadIdentityPools/services/providers/…", path: token}}]}
     - name: wal-google-credential         # wal.credential: an external_account credential.json
       configMap: {name: wal-google-credential}
   containers:
     - name: postgres
       image: ghcr.io/sustenaut/pg-backup:0.1.0-pg16
       args: [postgres, -c, archive_mode=on, -c, archive_timeout=60,
              -c, "archive_command=/usr/local/bin/wal-g wal-push %p"]
       env: &walg       # and the image's own POSTGRES_* and PGDATA
         - {name: WALG_GS_PREFIX, value: gs://sustenaut-auth-wal/keycloak}
         - {name: GOOGLE_APPLICATION_CREDENTIALS, value: /etc/wal-google/credential.json}
         - {name: WALG_LIBSODIUM_KEY, valueFrom: {secretKeyRef: {name: auth-wal, key: libsodium-key}}}
         - {name: WALG_LIBSODIUM_KEY_TRANSFORM, value: base64}
         - {name: WALG_PREVENT_WAL_OVERWRITE, value: "true"}
     - name: wal-g
       image: ghcr.io/sustenaut/pg-backup:0.1.0-pg16
       command: [/usr/local/bin/walg-loop]   # with PGHOST, PGUSER, PGDATABASE, PGPASSWORD too
   ```

   Both run as uid 999 and mount the data volume, the token (at the directory the credential's
   `credential_source.file` names) and the ConfigMap at `/etc/wal-google`. WAL-G (3.0.9, Go's
   Google libraries) reads the external_account file itself.
   `PGBACKUP_BASE_AT` (HHMM, UTC, by default `0247`) sets the nightly base backup, and
   `PGBACKUP_STATUS_EVERY` (minutes, by default 5) the status line:
   `{"fact": "wal_archive", "last_archived_time": …, "failed_count": …, "last_backup": …}`.

   **Two slots** (an active PostgreSQL and a standby, each with its own WAL-G prefix): set
   `PGBACKUP_SLOT` (this instance's slot) and `PGBACKUP_ACTIVE_FILE` (a mounted ConfigMap key
   holding the active slot's name) on both containers, and use
   `archive_command=/usr/local/bin/wal-push-active %p`. Only the active slot pushes WAL and takes
   base backups. A standby's archive_command fails, so PostgreSQL keeps its WAL. Its status line
   is `{"fact": "wal_archive", "slot": …, "standby": true, "pg_wal_bytes": …}`, which `pg.database`
   checks only on the slot that serves: there it is drift, since nothing is archived (the pod
   doesn't see the ConfigMap the API has, or the kubelet hasn't synced it yet). While standby, PostgreSQL's own log says "archive command failed" about once a
   minute: that is the standby keeping its WAL, not a fault. When the file names it, it starts
   archiving (the kept WAL first) and takes a base backup at once, with no restart.

   **Seeding the standby** (a slot switch, as auth's): `pgbackup-seed copy`, in a Job beside both
   instances, copies `SEED_DATABASE` from `SEED_FROM` to `SEED_TO`. It refuses when `SEED_TO_SLOT`
   is the slot `PGBACKUP_ACTIVE_FILE` names, or when anyone is connected to the database there;
   then it drops and makes the database again and pipes `pg_dump -Fc` into `pg_restore`. Tables in
   `SEED_EMPTY` (Keycloak's `jgroups_ping`, which names the live cluster's pods) come over empty,
   and it reads back that they are. `pgbackup-seed report` prints `SEED_REPORT`'s one value from
   the copy. Each ends with one `verdict:` line, "seeded" or "reported" first when it worked.
5. **A drill,** right after the change that switches the pod deploys: `./backups/pg-backup drill --wait`.

Times meant for people (retry times, what a drill restored to) are in the laptop's own time zone,
with the zone named; the restore target PostgreSQL gets, and WAL-G's own times, stay in UTC.

## In pubdeploy's walk: the `pg.database` need

pg-backup offers a need type to pubdeploy's walk, under the entry point group
`sustenaut.needs`, so a repository's `pubrules.json` can say its deploy needs a database pg-backup
looks after:

```json
"deploy": {"namespace": "auth", "needs": [{"type": "pg.database"}]}
```

| Key | Default | What it is |
|---|---|---|
| `statefulset` | `postgres` | The database's StatefulSet; it names the need, and must be the one `backups/pg-backup.json` names, or with `slots` any slot's |
| `backups` | `backups/pg-backup.json` | pg-backup's settings, in the repository |
| `container` | `wal-g` | The sidecar running `walg-loop`, whose log has the archive's status line |

With `slots`, the need checks the slot that serves: it reads the ConfigMap `slots.active` names,
the walk's account needs `get` on it, and the StatefulSet, sidecar log and prefix it checks are
that slot's. So one need follows a switch, and the standby, scaled to nothing, is no fault.

`./pubdeploy types` lists it once pg-backup's wheel is in the repository's deploy.providers.
pg-backup imports nothing from pubrules or pubdeploy: it has what their need types have by their
names.

**The check** (6 s, read-only) is the worst of:

1. `backups/pg-backup.json` as `check` reads it, in the deploy's namespace: else drift, with its first problem.
2. The StatefulSet, there and ready: else missing. Ready, it must reach the bucket with no key:
   it runs as `wal.serviceaccount`, has a projected token and the ConfigMap `wal.credential`, and
   its database and sidecar containers name that ConfigMap's `credential.json` in
   `GOOGLE_APPLICATION_CREDENTIALS`: else drift.
3. The last `wal_archive` status lines in the sidecar's last 50 log lines: drift when more archiving
   failed since the line before, when nothing was archived for 10 minutes while `pg_wal` grew, or
   when the last base backup is more than 26 hours old; unknown when there is no such line (the pod
   isn't on pg-backup's image).
4. The WAL Secret, with `libsodium-key` and nothing else (their names alone are read): one that still
   holds a bucket key, `gcs-key.json`, is drift, and the fulfil puts the Secret back without it.

kubectl that may not read something is unknown, naming the access it needs. The drill isn't in the
state yet, since no drill leaves a fact the check can read: a healthy database is ready, with the
drill in the details and "run `./backups/pg-backup drill --wait` and record it" as what to do.

**Operations** a run may carry through the need (`pubdeploy operate NAME ADDRESS`), in the cluster as
the Job's ServiceAccount. Both only read live and write in a fixed scratch namespace, so the
convergence engine may start them where a declaration in the state repository names them. Both work
on the slot that serves, whichever StatefulSet the need names, and are unknown when nothing says
which that is.

| Operation | ADDRESS | What it does |
|---|---|---|
| `upgrade-check` | the candidate image | `upgrade-check` below, in `upgrade.namespace` |
| `drill` | `latest` | A drill of the latest moment in `drill.namespace`, which may be `upgrade.namespace`: one run at a time, and one that finds something there stops |

The drill as a job needs no right in the live database: it writes nothing there, unlike the one at
a terminal, and compares nothing with it. Its facts are the slot, the base backup and its time, the
last commit the copy has (`until`, left out when nothing was written after the base backup) and its seconds.

**Fulfil** (grade auto, up to 300 s) does what `setup-secrets` does, through the walk's Bitwarden
writer and kubectl: the encryption key is made unless Bitwarden has it, and the WAL Secret is
applied with it alone, its manifest on kubectl's input, never on a command line. A walk without a Bitwarden write token says it needs one, and is run at a terminal.

## The commands

Run from the repository's root, signed in to the server's tailnet. Everything reaches the
server as `root@<server>` over ssh and runs `k3s kubectl` there.

| Command | When | Exit codes |
|---|---|---|
| `drill [--to T] [--wait]` | Monthly, and after any change to the backups or PostgreSQL: restores to 10 minutes ago (or T), times it, deletes it. `--wait`, right after a merge: first waits for the StatefulSet's rollout and for a base backup old enough (up to 40 minutes) | 0 `DRILL PASSED`, under 15 minutes; 2 `DRILL NOT RUN`, no base backup that old yet or the database not on pg-backup's image yet, with what to do; 1 `DRILL FAILED` |
| `restore --to T` | To look at, or get back, the database at a moment (`latest`, or a time with its zone) | 0; 3 no base backup before T; 2 bad arguments; 1 anything else |
| `promote NS` | To put a restore you've checked back as the live database | 0; 1 not promoted, for the reason given; 2 no terminal, or not a scratch namespace |
| `clean NS` | To delete a scratch restore | 0; 2 not a scratch namespace |
| `upgrade-check --candidate IMAGE [--in-cluster]` | Before the app's image moves to a new one (in practice the convergence engine, nightly, on a pull request that bumps it): tries the candidate on a restored copy, in the fixed namespace `upgrade.namespace` | 0 `UPGRADE CHECK PASSED`; 1 `UPGRADE CHECK FAILED`, each reason said; 2 can't run (no upgrade block, the namespace not empty, no base backup yet), or ended by SIGTERM, the namespace emptied first |
| `setup-secrets` | Once, and after a rebuild | 0; 1 |
| `check` | Any time: checks `backups/pg-backup.json`, touching nothing | 0; 2 |

A bad `backups/pg-backup.json` is exit 2 for every command.

**A restore to `latest` says whether the archive has a hole.** To PostgreSQL a WAL segment it can't
fetch is the end of the archive: it stops there, promotes and looks well, with whatever came after
missing. So before it starts, a restore to `latest` asks WAL-G for the archive's newest segment, and
afterwards checks that the replay went into it. One that ended earlier fails, with the time it
reached, and so does one whose segments can't be listed. For an upgrade check either is "can't run" (2),
since the candidate has nothing to do with it.
A restore to a moment needs no such check: PostgreSQL refuses to end before the moment.

**Two slots.** For a service with an active database and a standby (Sustenaut/auth's two-slot
deploy), `slots` in pg-backup.json lists each slot with its own `statefulset`, WAL-G `prefix`,
`deployment` and `selector`, and names the ConfigMap key (`slots.active`) where the live
cluster says which slot serves. `drill`, `restore`, `promote`, `clean` and `upgrade-check` then
work on the serving slot, or on the one `--slot NAME` names, and their first line says which,
with its StatefulSet and prefix. Two slots never share a name, a StatefulSet or a prefix, so one
slot's restore never reads or writes another's archive. `--slot` without `slots` is refused.

- **restore** makes `<namespace>-restore-<time>`, closed to all traffic by a network policy,
  copies the WAL Secret's encryption key into it, and runs the image the live StatefulSet runs,
  as that namespace's own `postgres`: the live `wal.credential`, acting as `wal.restore_account`
  instead, so it reads the archive and can never write into it (PostgreSQL there runs with
  `archive_mode` off too). It fetches the
  newest base backup from before the moment, replays WAL to it, promotes, and compares the
  check query's rows with live. It never touches the live namespace.
- **upgrade-check** needs an `upgrade` block and the repository's own manifests for its
  namespace: the network policies (the app's pods reach only the restore's PostgreSQL, by
  address, with no DNS; only the restore pod reaches Cloud Storage), the `postgres`
  ServiceAccount the restore runs as (Workload Identity must let it act as
  `wal.restore_account`), and the Role it runs as. A run that finds anything in the namespace
  stops. It restores the latest moment there, sets a throwaway password for the database user
  on the copy, then for the live app's image and for the candidate in turn: starts
  `upgrade.pod` (the repository's file, with `${IMAGE}`, `${DB_HOST}`, `${SECRET}` and
  `${ADMIN_ID}` filled in), waits for it to be ready, and runs `upgrade.recorder`'s `record`.
  Then `compare` on the two records, in its own pod. It prints the recorder's own comparison
  lines, never a record, and the error lines the candidate logged that the live image didn't on
  the same copy. Whatever happens, it deletes what it made there.
- **promote** runs only at a terminal, after you type `promote <namespace>`. It runs the dump
  CronJob once and waits for it, stops the app, and replaces the live database with
  `pg_dump | pg_restore --clean` in one transaction, so a failure leaves live as it was. Then it
  checks live against the restore and starts the app again, however it ends.
- **WAL-G v3.0.9's `wal-fetch` isn't used:** on Cloud Storage it gives up on the first
  compression it tries (`.lz4`), so restore reads each segment by its exact name with
  `wal-g st cat`. Segments are brotli (the image sets `WALG_COMPRESSION_METHOD`).

## Working on it

```sh
make venv && make check        # the suite, as CI runs it, with coverage
bin/pg-backup check            # this checkout's pg-backup, in a repository with backups/
```

The tests run against a fake server, so they need neither ssh nor a cluster.

## Releases

pubrel versions it by what changed: each pull request that changes code records it with
`pubrel add`, and `pubrel prepare` cuts a release pull request, by hand or in a release wave. Nothing is
edited on it: pyproject.toml's version is the only one here, and `consumer/pg-backup` names none until a
repository that copies it sets one. Merging it tags the release,
the wheel workflow attaches the wheel `backups/pg-backup` pins, and the publish workflow pushes the image.
[CHANGELOG.md](CHANGELOG.md) lists every release.

Apache-2.0.
