"""upgrade-check: a candidate image of the app, tried on a restored copy of the database before
the live app moves to it.

In the fixed scratch namespace (upgrade.namespace, the repository's own: its network policies,
its postgres ServiceAccount and the Role this runs as are made before any run), it restores the
latest moment as restore does, read-only from the archive. Then the app's pod (upgrade.pod, the
repository's file) starts on the copy with the image the live app runs, and the recorder reads what
it holds; then again with the candidate image, which migrates the copy as a deploy would. It passes
when the recorder's comparison finds nothing that vanished or changed, the database migrated to the
version the candidate says (upgrade.version_query), and the candidate's log has no error line the
live image's didn't have on the same copy. Whatever happens, it empties the namespace after, a SIGTERM included.

What it prints is what may be shown on a private page: outcomes, counts, the comparison's own
lines (the recorder decides what they show), and error lines from the app's log. Never a record.
"""

from __future__ import annotations

import json
import re
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from .config import Config
from .restore import Database, Ended, Stop, cleaned_up_when_ended, cleaning_up, restore
from .server import Server, ServerError

RUN_SECRET = "upgrade-run"
RECORDS = "upgrade-records"
# Kubernetes puts this ConfigMap in every namespace; it is not a run's.
ALWAYS_THERE = {"configmap/kube-root-ca.crt"}
READY = "20m"  # a migration of a large database can take a while
RECORD_SECONDS = 900


def substitute(value: Any, words: dict[str, str]) -> Any:
    """value with each ${NAME} in its strings replaced by words[NAME]."""
    if isinstance(value, str):
        return re.sub(r"\$\{([A-Z_]+)\}", lambda m: words.get(m.group(1), m.group(0)), value)
    if isinstance(value, list):
        return [substitute(item, words) for item in value]
    if isinstance(value, dict):
        return {key: substitute(item, words) for key, item in value.items()}
    return value


def error_lines(log: str, mark: str) -> set[str]:
    """The log's error lines, each without its time and thread, so the same error on two starts
    is one line: 2026-12-11 04:02:13,512 ERROR [org.x] (main) y reads ERROR [org.x] y."""
    found = set()
    for line in log.splitlines():
        if mark in line:
            line = re.sub(r"^\S+ \S+\s+", "", line.strip())
            found.add(re.sub(r"\s\([^)]*\)\s", " ", line, count=1))
    return found


class Run:
    """One upgrade-check: the namespace, the pods it starts, and how it waits for them."""

    def __init__(self, config: Config, server: Server, say: Callable[[str], None],
                 clock: Callable[[], float], sleep: Callable[[float], None], token: Callable[[int], str]):
        self.config, self.server, self.say = config, server, say
        self.clock, self.sleep, self.token = clock, sleep, token
        self.up = config.upgrade or {}
        self.ns = self.up.get("namespace", "")
        self.image_ids: dict[str, str] = {}

    def kubectl(self, *args: str, input: str | None = None, check: bool = True) -> str:
        return self.server.kubectl("-n", self.ns, *args, input=input, check=check)

    def leftovers(self) -> list[str]:
        names = self.kubectl("get", "pods,secrets,configmaps", "-o", "name").split()
        return sorted(name for name in names if name not in ALWAYS_THERE)

    def empty(self, wait: bool = True) -> None:
        """Without wait, the pods are told to go and may take a moment more: a run that was ended
        has seconds before it is killed, and the Secrets have to go too."""
        wal = self.config.wal
        how = ("--wait=true", "--timeout=5m") if wait else ("--wait=false",)
        self.kubectl("delete", "pods", "--all", "--ignore-not-found", *how, check=False)
        self.kubectl("delete", "secret", wal["secret"], RUN_SECRET, RECORDS, "--ignore-not-found", check=False)
        self.kubectl("delete", "configmap", wal["credential"], "--ignore-not-found", check=False)

    def address(self, pod: str) -> str:
        ip = self.kubectl("get", "pod", pod, "-o", "jsonpath={.status.podIP}").strip()
        if not ip:
            raise Stop(1, f"pod {pod} in {self.ns} has no address")
        return ip

    def finished(self, pod: str, seconds: int) -> tuple[int, str]:
        """Waits for a pod that runs once, and gives its exit code and its log."""
        deadline = self.clock() + seconds
        while True:
            phase = self.kubectl("get", "pod", pod, "-o", "jsonpath={.status.phase}", check=False).strip()
            if phase in ("Succeeded", "Failed"):
                break
            if self.clock() > deadline:
                raise Stop(1, f"pod {pod} in {self.ns} didn't finish in {seconds // 60} minutes")
            self.sleep(5)
        code = self.kubectl("get", "pod", pod, "-o",
                            "jsonpath={.status.containerStatuses[0].state.terminated.exitCode}").strip()
        return int(code or 1), self.kubectl("logs", pod, check=False)

    def recorder_pod(self, name: str, args: list[str], words: dict[str, str], admin_id: str = "",
                     records: bool = False) -> dict:
        recorder = self.up["recorder"]
        container: dict[str, Any] = {
            "name": "recorder", "image": recorder["image"], "args": substitute(args, words),
            "env": [{"name": "ADMIN_ID", "value": admin_id},
                    {"name": "ADMIN_SECRET", "valueFrom": {"secretKeyRef": {"name": RUN_SECRET, "key": "admin-secret"}}}],
            "resources": {"requests": {"cpu": "50m", "memory": "64Mi"}, "limits": {"memory": "512Mi"}},
            "securityContext": {"allowPrivilegeEscalation": False, "runAsNonRoot": True, "runAsUser": 65534},
        }
        spec: dict[str, Any] = {"restartPolicy": "Never", "automountServiceAccountToken": False, "containers": [container]}
        if records:
            container["volumeMounts"] = [{"name": "records", "mountPath": "/records", "readOnly": True}]
            spec["volumes"] = [{"name": "records", "secret": {"secretName": RECORDS}}]
        return {"apiVersion": "v1", "kind": "Pod", "spec": spec,
                "metadata": {"name": name, "namespace": self.ns, "labels": {"pg-backup/role": "recorder"}}}

    def phase(self, template: dict, image: str, db_host: str, which: str) -> tuple[dict, set[str]]:
        """The app with image on the copy, read by the recorder: its record and its error lines."""
        step = self.clock()
        admin_id = f"upgrade-{which}-{self.token(4)}"
        pod = substitute(template, {"IMAGE": image, "DB_HOST": db_host, "SECRET": RUN_SECRET, "ADMIN_ID": admin_id})
        meta = pod.setdefault("metadata", {})
        meta.update({"name": "app", "namespace": self.ns})
        meta.setdefault("labels", {})["pg-backup/role"] = "app"
        self.say(f"== The app with {image}")
        self.kubectl("apply", "-f", "-", input=json.dumps(pod))
        mark = self.up.get("error", " ERROR ")
        if not self.server.ok("-n", self.ns, "wait", "--for=condition=Ready", "pod/app", f"--timeout={READY}"):
            log = self.kubectl("logs", "app", "--all-containers", check=False)
            shown = "\n".join(f"   {line}" for line in sorted(error_lines(log, mark))[:20])
            raise Stop(1, f"the app with {image} didn't get ready in {READY}" + (f"; its error lines:\n{shown}" if shown else ""))
        self.say(f"   ready: {round(self.clock() - step)} s")
        # The image as the node pulled it, by digest: what a record of the run keeps.
        container = self.up["container"]
        self.image_ids[which] = self.kubectl(
            "get", "pod", "app", "-o", f'jsonpath={{.status.containerStatuses[?(@.name=="{container}")].imageID}}',
            check=False).strip()
        host = self.address("app")
        code, out = self.finished(*self._record(f"record-{which}", host, admin_id))
        if code != 0:
            raise Stop(1, f"the recorder couldn't read the app with {image} (exit {code})")
        try:
            record = json.loads(out)
        except ValueError:
            raise Stop(1, f"the recorder's reading of the app with {image} isn't JSON") from None
        errors = error_lines(self.kubectl("logs", "app", "--all-containers", check=False), mark)
        self.kubectl("delete", "pod", "app", "--wait=true", "--timeout=5m")
        self.say(f"   recorded, {len(errors)} error line(s) in its log: {round(self.clock() - step)} s in all")
        return record, errors

    def _record(self, name: str, host: str, admin_id: str) -> tuple[str, int]:
        self.kubectl("apply", "-f", "-", input=json.dumps(
            self.recorder_pod(name, self.up["recorder"]["record"], {"APP_HOST": host}, admin_id)))
        return name, RECORD_SECONDS

    def compare(self, before: dict, after: dict) -> tuple[int, str]:
        secret = {"apiVersion": "v1", "kind": "Secret", "type": "Opaque",
                  "metadata": {"name": RECORDS, "namespace": self.ns},
                  "stringData": {"before.json": json.dumps(before), "after.json": json.dumps(after)}}
        # create, not apply: apply keeps the whole object in an annotation, which may hold no more
        # than 256 KiB, and two records of auth's realms are more (29 Dec). The namespace was
        # emptied before the run, so the Secret is new; a Secret's own limit is 1 MiB.
        self.kubectl("create", "-f", "-", input=json.dumps(secret))
        words = {"BEFORE": "/records/before.json", "AFTER": "/records/after.json"}
        self.kubectl("apply", "-f", "-", input=json.dumps(
            self.recorder_pod("compare", self.up["recorder"]["compare"], words, records=True)))
        return self.finished("compare", RECORD_SECONDS)


def upgrade_check(config: Config, server: Server, candidate: str, say: Callable[[str], None] = print,
                  clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
                  token: Callable[[int], str] = secrets.token_hex, root: Path = Path("."),
                  facts: dict[str, str] | None = None,
                  now: Callable[[], datetime] = lambda: datetime.now(timezone.utc)) -> int:
    """0 passed, 1 failed (each reason said), 2 couldn't run. Stop for what stops it early,
    a SIGTERM included, once the namespace is emptied.
    facts, when given, gets what a record of the run keeps: the live and candidate images (by
    digest, as each app pod pulled them), the base backup the copy came from and its time, and
    when the restore finished (the copy holds the archive up to then)."""
    facts = {} if facts is None else facts
    if not config.upgrade:
        raise Stop(2, "backups/pg-backup.json has no upgrade block: nothing says how to try a candidate")
    if not re.fullmatch(r"[a-z0-9.-]+(:[0-9]+)?(/[a-z0-9._-]+)+(:[A-Za-z0-9._-]+)?(@sha256:[0-9a-f]{64})?", candidate):
        raise Stop(2, f"{candidate!r} isn't an image name")
    up = config.upgrade
    try:
        template = json.loads((root / up["pod"]).read_text())
    except (OSError, ValueError) as error:
        raise Stop(2, f"can't read the app's pod {up['pod']}: {error}") from None
    run = Run(config, server, say, clock, sleep, token)
    left = run.leftovers()
    if left:
        raise Stop(2, f"{run.ns} isn't empty ({', '.join(left)}): another run, or one that didn't clean up. "
                      f"Look, then empty it: k3s kubectl -n {run.ns} delete pods --all")
    jsonpath = f'{{.spec.template.spec.containers[?(@.name=="{up["container"]}")].image}}'
    live = server.kubectl("-n", config.namespace, "get", "deployment", config.app["deployment"], "-o",
                          f"jsonpath={jsonpath}").strip()
    if not live:
        raise Stop(2, f"no container {up['container']} in deployment {config.app['deployment']} (namespace {config.namespace})")
    facts.update({"live": live, "candidate": candidate})
    start = clock()
    failures: list[str] = []
    wait = True
    with cleaned_up_when_ended():
        try:
            restore(config, server, "latest", say=say, clock=clock, sleep=sleep, into=run.ns, facts=facts)
            facts["restored_at"] = now().strftime("%Y-%m-%dT%H:%M:%SZ")
            db_host = run.address("restore")
            password = token(24)
            Database(config, server).scratch_secret(run.ns, f"alter user \"{config.user}\" password '{password}';")
            run.kubectl("apply", "-f", "-", input=json.dumps({
                "apiVersion": "v1", "kind": "Secret", "type": "Opaque",
                "metadata": {"name": RUN_SECRET, "namespace": run.ns},
                "stringData": {"db-password": password, "admin-secret": token(24)}}))
            before, live_errors = run.phase(template, live, db_host, "before")
            after, errors = run.phase(template, candidate, db_host, "after")
            facts.update({"live_image_id": run.image_ids.get("before", ""),
                          "candidate_image_id": run.image_ids.get("after", "")})

            say("== What the candidate changed")
            query = up.get("version_query")
            if query:
                migrated = Database(config, server).scratch(run.ns, query)
                version = str(after.get("version", "")) if isinstance(after, dict) else ""
                if migrated != version:
                    failures.append(f"the database is at {migrated or 'no version'}, the candidate says {version or 'none'}")
                else:
                    say(f"   the database migrated to {migrated}")
            new = sorted(errors - live_errors)
            if new:
                failures.append(f"{len(new)} error line(s) the live image didn't log on the same copy:\n"
                                + "\n".join(f"   {line}" for line in new))
            else:
                say(f"   no new error lines ({len(live_errors)} the live image logs too)")
            code, out = run.compare(before, after)
            for line in out.splitlines():
                say(f"   {line}")
            if code == 1:
                failures.append("the recorder found something that vanished or changed (above)")
            elif code != 0:
                failures.append(f"the recorder's comparison couldn't run (exit {code})")
        except ServerError as error:
            failures.append(f"{error}\n{error.output}".strip())
        except Stop as error:
            if isinstance(error, Ended):
                wait = False
                raise
            if error.code == 3:
                raise Stop(2, str(error)) from None
            failures.append(str(error))
        finally:
            cleaning_up()
            run.empty(wait)
    took = round(clock() - start)
    if failures:
        say(f"UPGRADE CHECK FAILED: {live} -> {candidate}, {took} s")
        for failure in failures:
            say(f" - {failure}")
        return 1
    say(f"UPGRADE CHECK PASSED: {live} -> {candidate}, {took} s")
    return 0
