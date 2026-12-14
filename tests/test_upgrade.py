"""Steps for upgrade-check, on the fake server."""

import json
import shlex
import sys
from pathlib import Path

from pytest_bdd import given, parsers, scenarios, when

from pg_backup import cli
from pg_backup.config import load
from datetime import datetime, timezone
from types import SimpleNamespace

from pg_backup.need import PgDatabase
from pg_backup.server import InCluster
from pg_backup.upgrade import upgrade_check

from conftest import ROOT

scenarios("upgrade.feature")


@given(parsers.parse('an empty auth-upgrade where the live app runs "{image}"'))
def empty_upgrade_namespace(ctx, image):
    server = ctx.server
    server.on("*-n auth-upgrade get pods,secrets,configmaps -o name*", "configmap/kube-root-ca.crt\n")
    server.on("*-n auth get deployment keycloak -o*keycloak*", image)
    server.on("*-n auth-upgrade get pod restore -o*podIP*", "10.42.0.5")
    server.on("*-n auth-upgrade get pod app -o*podIP*", "10.42.0.6")
    server.on("*-n auth-upgrade get pod * -o*status.phase*", "Succeeded")
    server.on("*-n auth-upgrade get pod * -o*exitCode*", "0")
    server.on("*-n auth-upgrade logs app --all-containers*", "2026-11-06 07:20:00,101 INFO [org.x] (main) started")
    server.on("*-n auth-upgrade logs record-before*", json.dumps({"version": "26.8.0", "realms": {"family": {}}}))
    server.on("*-n auth-upgrade logs record-after*", json.dumps({"version": "26.8.2", "realms": {"family": {}}}))
    server.on("*migration_model*", "26.8.2\n")
    server.on("*-n auth-upgrade logs compare*", "nothing vanished or changed\n")


@given(parsers.parse('a file "{path}" copied from "{source}" without its upgrade block'))
def copied_without_upgrade(ctx, path, source):
    data = json.loads((ROOT / source).read_text())
    data.pop("upgrade")
    Path(path).write_text(json.dumps(data))


@when(parsers.parse('upgrade-check tries "{candidate}"'))
def tries(ctx, candidate):
    ctx.attempt(lambda: sys.exit(upgrade_check(load(), ctx.server, candidate, clock=iter(range(0, 10**6, 3)).__next__,
                                               sleep=lambda s: None, token=lambda n: "t" * n)))


@when(parsers.parse('the pg.database need runs the operation "{name}" on "{address}"'))
def operates(ctx, name, address):
    """As pubdeploy's `operate` asks it in a Job: the walk's Context in auth, the fake server as
    the cluster."""
    walk = SimpleNamespace(root=".", namespace="auth")
    need = SimpleNamespace(name="pg.database:postgres", params={})
    ctx.attempt(lambda: PgDatabase(server=lambda: ctx.server, now=lambda: datetime(2026, 11, 6, 7, 40, tzinfo=timezone.utc)).operate(need, walk, name, address, say=lambda line: None))


@when(parsers.parse('kubectl runs in the cluster with "{words}"'))
def in_cluster(ctx, words):
    ctx.attempt(lambda: InCluster().kubectl(*shlex.split(words)))


@when(parsers.parse('kubectl runs in the cluster with "{words}", unchecked'))
def in_cluster_unchecked(ctx, words):
    ctx.attempt(lambda: InCluster().kubectl(*shlex.split(words), check=False))


@when(parsers.parse('the cluster is asked to run "{command}"'))
def in_cluster_run(ctx, command):
    ctx.attempt(lambda: InCluster().run(command))


@when("the cluster is asked to pipe one kubectl into another")
def in_cluster_pipe(ctx):
    ctx.attempt(lambda: InCluster().pipe(("get", "x"), ("apply", "-f", "-")))


@when(parsers.parse('pg-backup runs "{command}"'))
def pg_backup_runs(ctx, command):
    ctx.attempt(lambda: sys.exit(cli.main(shlex.split(command))))


@given(parsers.parse('there is no file "{path}"'))
def no_file(path):
    Path(path).unlink()
