"""Restoring from the WAL archive into a scratch namespace, deleting one, and putting one back.

A restore never touches the live namespace. It makes <namespace>-restore-<when it ran>, which a
network policy closes to all traffic, copies the WAL Secret into it, and starts the image the
live StatefulSet runs. There it fetches the newest base backup made before the moment, replays
the archived WAL up to it, and promotes. Then it compares the restore with the live database by
the check query, and prints how long each step took. It leaves the namespace for a look.

Promote replaces the live database with a restore's, after a typed confirmation at a terminal:
the dump job first, then the app stopped, then pg_dump | pg_restore --clean in one transaction,
so a failure leaves live as it was, and the app started again however it ends.
"""

from __future__ import annotations

import json
import re
import shlex
import signal
import sys
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Callable, Iterator

from .config import Config
from .server import Server, ServerError


class Stop(Exception):
    """Ends a command with an exit code and a reason: 1 failed, 2 can't run as asked,
    3 no base backup made before the moment."""

    def __init__(self, code: int, reason: str):
        super().__init__(reason)
        self.code = code


class Hole(Stop):
    """The archive has a segment that can't be read, so a restore to the latest moment ends before it,
    or its segments can't be listed, so nothing says whether it has. Either is the archive's fault."""


class Ended(Stop):
    """SIGTERM: whoever ran the command ended it before it was done, so it says nothing about
    what it was checking."""

    def __init__(self) -> None:
        super().__init__(2, "ended by SIGTERM before it was done")


def cleaning_up() -> None:
    """From here to the end of cleaned_up_when_ended, SIGTERM is ignored."""
    if threading.current_thread() is threading.main_thread():
        signal.signal(signal.SIGTERM, signal.SIG_IGN)


@contextmanager
def cleaned_up_when_ended() -> Iterator[None]:
    """Within it, SIGTERM raises Ended where the program is, so what a command cleans up it
    cleans up then too; without it Python stops at once and runs no `finally`. A second SIGTERM
    changes nothing: the cleaning up is under way. A command that starts cleaning up by itself
    calls cleaning_up first, so a SIGTERM then can't stop it halfway. Signals reach only the main thread; elsewhere
    this does nothing."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def ended(number: int, frame: object) -> None:
        cleaning_up()
        raise Ended

    before = signal.signal(signal.SIGTERM, ended)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, before)


SOCKET = "/var/run/postgresql"

# Not wal-fetch: in WAL-G v3.0.9 on Cloud Storage it looks for a segment as .lz4 first, takes
# the 404 for an error and gives up, so it can't fetch anything. st cat reads the one name the
# archive uses (.br, the image's WALG_COMPRESSION_METHOD), and fails for a name that isn't
# there, which is how recovery learns it has reached the end. The .part keeps a failed fetch
# from leaving half a segment where PostgreSQL would read it.
RESTORE_COMMAND = "wal-g st cat wal_005/%f.br --decrypt --decompress > %p.part && mv %p.part %p"


def parse_target(text: str) -> datetime | None:
    """A moment with its zone, as PostgreSQL's recovery_target_time takes it; None for latest."""
    if text == "latest":
        return None
    normal = re.sub(r"([+-]\d\d)$", r"\1:00", text.strip().replace("Z", "+00:00"))
    try:
        moment = datetime.fromisoformat(normal)
    except ValueError:
        raise Stop(2, f"can't read {text!r} as a time: give it with its zone, as 2026-11-05 14:32:00+00") from None
    if moment.tzinfo is None:
        raise Stop(2, f"{text!r} has no zone: add one, as +00")
    return moment.astimezone(timezone.utc)


def pg_time(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%d %H:%M:%S+00")


def stamp(now: datetime | None = None) -> str:
    return (now or datetime.now(timezone.utc)).strftime("%Y%m%d%H%M%S")


def backup_time(text: str) -> datetime:
    """WAL-G's time for a backup, as 2026-11-06T06:14:28.153025Z."""
    return datetime.fromisoformat(re.sub(r"\.\d+", "", text).replace("Z", "+00:00"))


def choose_backup(backups: list[dict], target: datetime | None) -> str | None:
    """The newest base backup made at or before the moment, or the newest of all for latest."""
    fit = [entry for entry in backups if target is None or backup_time(entry["time"]) <= target]
    return max(fit, key=lambda entry: backup_time(entry["time"]))["backup_name"] if fit else None


def oldest_backup(backups: list[dict]) -> str | None:
    return min((entry["time"] for entry in backups), default=None)


def reader_credential(credential: dict, config: Config) -> dict:
    """The live credential file (wal.credential's credential.json), acting as the read-only
    restore account instead: a restore reads the archive and can never write into it."""
    url = str(credential.get("service_account_impersonation_url", ""))
    if credential.get("type") != "external_account" or "/serviceAccounts/" not in url:
        raise Stop(1, f"the ConfigMap {config.wal['credential']} holds no external_account credential that impersonates")
    base = url.split("/serviceAccounts/", 1)[0]
    return credential | {"service_account_impersonation_url":
                         f"{base}/serviceAccounts/{config.wal['restore_account']}:generateAccessToken"}


SEGMENT = re.compile(r"[0-9A-F]{8}([0-9A-F]{8})([0-9A-F]{8})")
# Where the replay ended, in bytes, a segment's size, and the last commit replayed (empty when
# nothing was committed after the base backup). All three stay as they are after the promotion.
REPLAYED = ("select concat_ws('|', (pg_last_wal_replay_lsn() - '0/0'::pg_lsn)::text, "
            "(select setting from pg_settings where name = 'wal_segment_size'), "
            "coalesce(to_char(pg_last_xact_replay_timestamp() at time zone 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS\"Z\"'), ''))")


def newest_segment(shown: str) -> str:
    """The archive's newest WAL segment, from `wal-g wal-show --detailed-json`: the last one of the
    newest timeline, which is the one recovery follows. "" when the answer names none."""
    try:
        timelines = json.loads(shown)
        return str(max(timelines, key=lambda t: int(t["id"]))["end_segment"]) if timelines else ""
    except (ValueError, KeyError, TypeError):
        return ""


def replayed(answer: str, newest: str) -> tuple[bool, str]:
    """Whether the replay went into the archive's newest segment, and the last commit's time.

    To PostgreSQL a segment it can't fetch is the end of the archive: it stops there, promotes and
    looks well. So a replay that ended before the newest segment, or right at its first byte, left
    something out. One that read it all ends inside it, or at the first byte after it."""
    end, size, commit = answer.strip().split("|")
    log, number = (int(part, 16) for part in SEGMENT.fullmatch(newest).groups())
    return int(end) > (log << 32) + number * int(size), commit


def scratch_spec(config: Config, namespace: str, image: str, credential: dict, fixed: bool = False) -> dict:
    """The closed network policy, the restore's ServiceAccount and credential ConfigMap, and the
    restore pod, as one List for kubectl apply. The pod reaches the bucket as
    wal.restore_account, read-only, through Workload Identity: its projected token has the
    live credential's audience and lands where that credential reads it. In a fixed namespace
    (upgrade-check's) the network policies and the ServiceAccount are the repository's own
    manifests', made before any run, so only the ConfigMap and the pod are applied."""
    wal = config.wal
    token_file = str(credential["credential_source"]["file"])
    token_dir, token_path = token_file.rsplit("/", 1)
    env = [
        {"name": "PGDATA", "value": "/restore/pgdata"},
        {"name": "WALG_GS_PREFIX", "value": f"gs://{wal['bucket']}/{wal['prefix']}"},
        {"name": "GOOGLE_APPLICATION_CREDENTIALS", "value": "/etc/wal-google/credential.json"},
        {"name": "WALG_LIBSODIUM_KEY", "valueFrom": {"secretKeyRef": {"name": wal["secret"], "key": "libsodium-key"}}},
        {"name": "WALG_LIBSODIUM_KEY_TRANSFORM", "value": "base64"},
    ]
    account = {"apiVersion": "v1", "kind": "ServiceAccount",
               "metadata": {"name": wal["serviceaccount"], "namespace": namespace},
               "automountServiceAccountToken": False}
    configmap = {"apiVersion": "v1", "kind": "ConfigMap",
                 "metadata": {"name": wal["credential"], "namespace": namespace},
                 "data": {"credential.json": json.dumps(credential, indent=2) + "\n"}}
    pod = {
        "apiVersion": "v1", "kind": "Pod",
        "metadata": {"name": "restore", "namespace": namespace, "labels": {"pg-backup/role": "restore"}},
        "spec": {
            "serviceAccountName": wal["serviceaccount"],
            "automountServiceAccountToken": False,
            "restartPolicy": "Never",
            "securityContext": {"runAsUser": 999, "runAsGroup": 999, "fsGroup": 999},
            "containers": [{
                "name": "postgres", "image": image, "command": ["sleep", "86400"], "env": env,
                "resources": {"requests": {"cpu": "100m", "memory": "128Mi"}, "limits": {"memory": "512Mi"}},
                "volumeMounts": [{"name": "restore", "mountPath": "/restore"},
                                 {"name": "google-token", "mountPath": token_dir, "readOnly": True},
                                 {"name": "wal-google-credential", "mountPath": "/etc/wal-google", "readOnly": True}],
            }],
            "volumes": [{"name": "restore", "emptyDir": {}},
                        {"name": "google-token", "projected": {"sources": [{"serviceAccountToken": {
                            "audience": credential["audience"], "path": token_path, "expirationSeconds": 3600}}]}},
                        {"name": "wal-google-credential", "configMap": {"name": wal["credential"]}}],
        },
    }
    policy = {
        "apiVersion": "networking.k8s.io/v1", "kind": "NetworkPolicy",
        "metadata": {"name": "closed", "namespace": namespace},
        "spec": {"podSelector": {}, "policyTypes": ["Ingress"]},
    }
    items = [configmap, pod] if fixed else [policy, account, configmap, pod]
    return {"apiVersion": "v1", "kind": "List", "items": items}


def copied_secret(secret: dict, namespace: str) -> dict:
    """The WAL Secret, in the scratch namespace, with the encryption key alone."""
    data = {k: v for k, v in (secret.get("data") or {}).items() if k == "libsodium-key"}
    return {key: secret[key] for key in ("apiVersion", "kind", "type")} | {
        "data": data, "metadata": {"name": secret["metadata"]["name"], "namespace": namespace}}


class Database:
    """The check query, run in the live database or in a scratch restore."""

    def __init__(self, config: Config, server: Server):
        self.config = config
        self.server = server

    def live(self, query: str) -> str:
        c = self.config
        return self.server.kubectl("-n", c.namespace, "exec", c.pod, "-c", c.container, "--",
                                   "psql", "-U", c.user, "-d", c.database, "-Atc", query).strip()

    def scratch(self, namespace: str, query: str) -> str:
        c = self.config
        return self.server.kubectl("-n", namespace, "exec", "restore", "--",
                                   "psql", "-h", SOCKET, "-U", c.user, "-d", c.database, "-Atc", query).strip()

    def scratch_secret(self, namespace: str, statement: str) -> None:
        """A statement that holds a secret, on the scratch restore's standard input: never on a
        command line, where the node's process list and an audit log would show it."""
        c = self.config
        self.server.kubectl("-n", namespace, "exec", "-i", "restore", "--",
                            "psql", "-h", SOCKET, "-U", c.user, "-d", c.database, "-At",
                            "-v", "ON_ERROR_STOP=1", "-f", "-", input=statement + "\n")

    def missing(self, rows: str) -> list[str]:
        names = {line.split(" ", 1)[0] for line in rows.splitlines() if line}
        return [name for name in self.config.check["required"] if name not in names]


def side_by_side(restored: str, live: str) -> list[str]:
    left, right = restored.splitlines(), live.splitlines()
    width = max(len(left), len(right))
    left += [""] * (width - len(left))
    right += [""] * (width - len(right))
    return [f"   {a}|{b}" for a, b in zip(left, right)]


def restore(config: Config, server: Server, target_text: str, say: Callable[[str], None] = print,
            clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
            into: str | None = None, facts: dict[str, str] | None = None) -> str:
    """Restores into a new scratch namespace and returns its name. A failure after the
    namespace exists carries its name as .namespace, so the drill can delete it. With into, it
    restores into that existing namespace instead (upgrade-check's fixed one, which the caller
    empties), its PostgreSQL listening on the pod's address too, and compares nothing with live.
    facts, when given, gets the base backup the copy came from (backup, backup_time)."""
    if into is not None:
        return _restore(config, server, target_text, into, lambda: None, say, clock, sleep, fixed=True, facts=facts)
    namespace = f"{config.namespace}-restore-{stamp()}"
    created = False

    def made() -> None:
        nonlocal created
        created = True

    try:
        return _restore(config, server, target_text, namespace, made, say, clock, sleep, facts=facts)
    except (Stop, ServerError) as error:
        error.namespace = namespace if created else None
        raise


def _restore(config: Config, server: Server, target_text: str, namespace: str, made: Callable[[], None],
             say: Callable[[str], None], clock: Callable[[], float], sleep: Callable[[float], None],
             fixed: bool = False, facts: dict[str, str] | None = None) -> str:
    target = parse_target(target_text)
    shown = "latest" if target is None else pg_time(target)
    jsonpath = f'{{.spec.template.spec.containers[?(@.name=="{config.container}")].image}}'
    image = server.kubectl("-n", config.namespace, "get", "statefulset", config.statefulset, "-o", f"jsonpath={jsonpath}").strip()
    if not image:
        raise Stop(1, f"no container {config.container} in statefulset {config.statefulset} (namespace {config.namespace})")
    start = clock()
    when = "" if target is None else f" ({target.astimezone():%H:%M:%S %Z})"
    say(f"== Restoring to {shown}{when} into {namespace}")

    def took(what: str, since: float) -> None:
        say(f"   {what}: {round(clock() - since)} s")

    step = clock()
    if not fixed:
        server.kubectl("create", "namespace", namespace)
        made()
    secret = json.loads(server.kubectl("-n", config.namespace, "get", "secret", config.wal["secret"], "-o", "json"))
    server.kubectl("apply", "-f", "-", input=json.dumps(copied_secret(secret, namespace)))
    live = json.loads(server.kubectl("-n", config.namespace, "get", "configmap", config.wal["credential"], "-o", "json"))
    credential = reader_credential(json.loads((live.get("data") or {}).get("credential.json") or "{}"), config)
    server.kubectl("apply", "-f", "-", input=json.dumps(scratch_spec(config, namespace, image, credential, fixed)))
    server.kubectl("-n", namespace, "wait", "--for=condition=Ready", "pod/restore", "--timeout=5m")
    took("namespace and pod", step)

    def in_pod(command: str, check: bool = True) -> str:
        return server.kubectl("-n", namespace, "exec", "restore", "--", "sh", "-c", command, check=check)

    if not in_pod("command -v wal-g", check=False).strip():
        # Usually a deploy that hasn't finished: the StatefulSet still runs the image from before.
        stop = Stop(1, f"{config.namespace}'s StatefulSet {config.statefulset} runs {image}, which has no wal-g: "
                       "it isn't pg-backup's image yet. Has the deploy that moves it finished?")
        stop.old_image = image
        raise stop

    if target is not None:
        cover(config, server, target, say, clock, sleep)

    step = clock()
    listed = in_pod("wal-g backup-list --json 2>/dev/null", check=False).strip()
    backups = json.loads(listed) if listed.startswith("[") else []
    backup = choose_backup(backups, target)
    if backup is None:
        # 3, not 1: nothing is broken, the archive just doesn't reach back that far.
        oldest = oldest_backup(backups)
        stop = Stop(3, f"no base backup made before {shown}; the oldest is {oldest or 'not there yet'} (the archive keeps 14 days)")
        stop.oldest = oldest
        raise stop
    say(f"   base backup {backup}")
    if facts is not None:
        facts["backup"] = backup
        facts["backup_time"] = next((str(e["time"]) for e in backups if e.get("backup_name") == backup), "")
    newest = ""
    if target is None:
        # Before the replay: what arrives while it runs is not asked of it.
        newest = newest_segment(in_pod("wal-g wal-show --detailed-json 2>/dev/null", check=False))
        if not SEGMENT.fullmatch(newest):
            raise Hole(1, "the archive's WAL segments couldn't be listed, so nothing would say whether the restore is whole")
    in_pod(f'wal-g backup-fetch "$PGDATA" {shlex.quote(backup)} >/dev/null')
    took("base backup fetched", step)

    step = clock()
    settings = [f"restore_command = '{RESTORE_COMMAND}'", "recovery_target_action = 'promote'", "archive_mode = 'off'"]
    if target is not None:
        settings.append(f"recovery_target_time = '{shown}'")
    lines = shlex.quote("\n".join(settings) + "\n")
    in_pod(f'printf %s {lines} >> "$PGDATA/postgresql.auto.conf" && touch "$PGDATA/recovery.signal" && '
           f'chmod 0700 "$PGDATA" && pg_ctl -D "$PGDATA" -l /restore/postgres.log -w -t 1800 '
           + ("-o \"-c listen_addresses='*'\" " if fixed else "") + 'start >/dev/null')
    deadline = clock() + 1800
    db = Database(config, server)
    while True:
        try:
            if db.scratch(namespace, "select pg_is_in_recovery()") == "f":
                break
        except ServerError:
            pass
        # pg_ctl status exits 3 once PostgreSQL has stopped, as it does when recovery fails.
        if not in_pod('pg_ctl -D "$PGDATA" status >/dev/null && echo up', check=False).strip():
            log = in_pod("tail -n 8 /restore/postgres.log", check=False).rstrip()
            raise Stop(1, f"the restore's PostgreSQL stopped during recovery; the end of its log:\n{log}")
        if clock() > deadline:
            raise Stop(1, f"the restore in {namespace} didn't finish recovery in 30 minutes: see /restore/postgres.log there")
        sleep(2)
    took("WAL replayed, promoted", step)

    if newest:
        whole, commit = replayed(db.scratch(namespace, REPLAYED), newest)
        since = next((str(e["time"]) for e in backups if e.get("backup_name") == backup), backup)
        reaches = commit or f"the base backup of {since}"
        if not whole:
            raise Hole(1, f"the archive has a hole: its newest WAL segment is {newest}, and the restore could "
                          f"read it only up to {reaches}")
        say(f"   everything the archive has, until {reaches}" + ("" if commit else ", and nothing was written after it"))
        if facts is not None and commit:  # a fact with no value would run into the next one
            facts["until"] = commit

    query = config.check["query"]
    restored = db.scratch(namespace, query)
    if fixed:
        missing = db.missing(restored)
        if missing:
            raise Stop(1, f"the restore has no {', '.join(missing)}")
        took("in all", start)
        return namespace
    live = db.live(query)
    say("== Restored | live now")
    for line in side_by_side(restored, live):
        say(line)
    missing = db.missing(restored)
    if missing:
        raise Stop(1, f"the restore has no {', '.join(missing)}")
    took("in all", start)
    say(f"Look with: ssh root@{config.server} k3s kubectl -n {namespace} exec -it restore -- psql -h {SOCKET} -U {config.user} -d {config.database}")
    say(f"Then: ./backups/pg-backup clean {namespace}, or to put it back: ./backups/pg-backup promote {namespace}")
    return namespace


def scratch_or_stop(config: Config, namespace: str) -> str:
    rebuilt = config.scratch(namespace)
    if rebuilt is None:
        raise Stop(2, f"{namespace} isn't a scratch restore ({config.namespace}-restore-<14 digits>)")
    return rebuilt


def cover(config: Config, server: Server, target: datetime, say: Callable[[str], None],
          clock: Callable[[], float], sleep: Callable[[float], None]) -> None:
    """Makes the archive reach past the moment, so recovery can stop there rather than run out
    of WAL first. A database nobody wrote to since then has nothing archived after it, and
    PostgreSQL won't stop at a moment past the end of its WAL. So when the live server's last
    archived segment is older than the moment, it commits one WAL message on live (no table
    changes, a commit record timestamped now), closes the segment, and waits for it to be
    archived."""
    db = Database(config, server)
    last = db.live("select coalesce(extract(epoch from last_archived_time), 0)::bigint from pg_stat_archiver")
    if int(last or 0) > target.timestamp():
        return
    say("   the archive ends before the moment (nothing written since): closing a WAL segment on live")
    segment = db.live("begin; select pg_logical_emit_message(true, 'pg-backup', 'drill'); commit; "
                      "select pg_walfile_name(pg_switch_wal())").splitlines()[-1].strip()
    deadline = clock() + 180
    while db.live("select coalesce(last_archived_wal, '') from pg_stat_archiver") < segment:
        if clock() > deadline:
            raise Stop(1, f"live didn't archive WAL segment {segment} in 3 minutes: see the wal-g container's log")
        sleep(5)


def clean(config: Config, server: Server, namespace: str) -> None:
    namespace = scratch_or_stop(config, namespace)
    server.kubectl("delete", "namespace", namespace, "--wait=false")


def promote(config: Config, server: Server, namespace: str, say: Callable[[str], None] = print,
            ask: Callable[[str], str] = input, interactive: Callable[[], bool] = sys.stdin.isatty) -> None:
    namespace = scratch_or_stop(config, namespace)
    db = Database(config, server)
    try:
        promoted = db.scratch(namespace, "select pg_is_in_recovery()") == "f"
    except ServerError:
        promoted = False
    if not promoted:
        raise Stop(1, f"{namespace} has no promoted restore running (see ./backups/pg-backup restore)")
    query = config.check["query"]
    restored = db.scratch(namespace, query)
    live = db.live(query)
    missing = db.missing(restored)
    if missing:
        raise Stop(1, f"the restore has no {', '.join(missing)}: not promoting it")
    target = server.kubectl("-n", namespace, "exec", "restore", "--", "sh", "-c",
                            "sed -n \"s/^recovery_target_time = //p\" \"$PGDATA/postgresql.auto.conf\"").strip().strip("'")
    say(f"== Promote {namespace}, restored to {target or 'the latest change'}, over the live database")
    say("   restore | live now")
    for line in side_by_side(restored, live):
        say(line)
    say(f"   {config.app['deployment']} stops for this, and everything since that moment is replaced.")
    if not interactive():
        raise Stop(2, "promote asks for a typed confirmation: run it at a terminal")
    if ask(f"   Type 'promote {namespace}' to go on: ").strip() != f"promote {namespace}":
        raise Stop(1, "not promoted: nothing changed")

    c = config
    job = f"pre-promote-{stamp()}"
    say(f"== The live database to gs://{c.dump['bucket']} first (job {job})")
    server.kubectl("-n", c.namespace, "create", "job", job, f"--from=cronjob/{c.dump['cronjob']}")
    if not server.ok("-n", c.namespace, "wait", "--for=condition=complete", f"job/{job}", "--timeout=10m"):
        raise Stop(1, f"the dump job {job} didn't complete: not promoting (k3s kubectl -n {c.namespace} logs job/{job})")

    deployment = c.app["deployment"]
    replicas = server.kubectl("-n", c.namespace, "get", "deployment", deployment, "-o", "jsonpath={.spec.replicas}").strip() or "1"
    say(f"== Stopping {deployment}")
    try:
        server.kubectl("-n", c.namespace, "scale", "deployment", deployment, "--replicas=0")
        server.kubectl("-n", c.namespace, "wait", "--for=delete", "pod", "-l", c.app["selector"], "--timeout=5m")
        say("== Replacing the live database with the restore's")
        dump = ("-n", namespace, "exec", "restore", "--",
                "pg_dump", "-h", SOCKET, "-U", c.user, "-d", c.database, "-Fc")
        load = ("-n", c.namespace, "exec", "-i", c.pod, "-c", c.container, "--",
                "pg_restore", "-U", c.user, "-d", c.database, "--clean", "--if-exists", "--no-owner",
                "--single-transaction", "--exit-on-error")
        try:
            # One transaction: on any error pg_restore stops, it rolls back, and live is as it was.
            server.pipe(dump, load)
        except ServerError as error:
            raise Stop(1, f"pg_restore failed and rolled back: the live database is unchanged\n{error.output}") from None
        after = db.live(query)
        if after != restored:
            raise Stop(1, "after the promote, live doesn't match the restore:\n" + "\n".join(side_by_side(restored, after)))
        say("   live now matches the restore")
    finally:
        say(f"== Starting {deployment}")
        server.kubectl("-n", c.namespace, "scale", "deployment", deployment, f"--replicas={replicas}")
        server.kubectl("-n", c.namespace, "rollout", "status", f"deployment/{deployment}", "--timeout=10m", check=False)
    say(f"Promoted. The database as it was before is the newest dump in gs://{c.dump['bucket']} (job {job}).")
    say(f"When it looks right: ./backups/pg-backup clean {namespace}")
