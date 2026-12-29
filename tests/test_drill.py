"""Steps for the drill, and for waiting until one can run."""

import json
import sys
import time
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

from pytest_bdd import given, parsers, scenarios, then, when

from pg_backup.config import load
from pg_backup.drill import drill, drill_job, wait_until_ready
from pg_backup.need import PgDatabase

scenarios("drill.feature")


@given(parsers.parse("the drill's restore takes {seconds:d} seconds"))
def restore_takes(ctx, seconds):
    ctx.drill_clock = iter([0, seconds]).__next__


def _drill(ctx, to):
    time.tzset()
    clock = getattr(ctx, "drill_clock", iter([0, 15]).__next__)
    sys.exit(drill(load(), ctx.server, to, now=ctx.now, clock=clock))


@when("the drill runs")
def drill_runs(ctx):
    ctx.attempt(lambda: _drill(ctx, None))


@when(parsers.parse('the drill runs to "{moment}"'))
def drill_runs_to(ctx, moment):
    ctx.attempt(lambda: _drill(ctx, moment))


@given(parsers.parse('pg-backup.json has a drill block for "{namespace}"'))
def drill_block(namespace):
    path = Path("backups/pg-backup.json")
    path.write_text(json.dumps({**json.loads(path.read_text()), "drill": {"namespace": namespace}}))


@given(parsers.parse('"{namespace}" holds nothing of a run'))
def nothing_there(ctx, namespace):
    ctx.server.on(f"*-n {namespace} get pods,secrets,configmaps -o name*", "configmap/kube-root-ca.crt\n")


@when(parsers.parse("the drill runs as a job, its restore taking {seconds:d} seconds"))
def job_runs(ctx, seconds):
    ticks = iter([0])
    ctx.attempt(lambda: sys.exit(drill_job(load(), ctx.server, clock=lambda: next(ticks, seconds))))


@when(parsers.parse('the pg.database need runs the operation "drill" on "{address}"'))
def operates(ctx, address):
    """As pubdeploy's `operate` asks it in a Job: the walk's Context in auth, the fake server as the cluster."""
    walk = SimpleNamespace(root=".", namespace="auth")
    need = SimpleNamespace(name="pg.database:postgres", params={})
    ctx.attempt(lambda: PgDatabase(server=lambda: ctx.server).operate(need, walk, "drill", address, say=lambda line: None))


@then(parsers.parse('no detail starts with "{start}"'))
def no_detail(ctx, start):
    assert not [line for line in ctx.outcome.value.details if line.startswith(start)]


class Clock:
    """now() and sleep() over one fake time, from the scenario's moment; each sleep says so."""

    def __init__(self, start):
        self.at = start

    def now(self):
        return self.at

    def sleep(self, seconds):
        print(f"(slept {seconds} s)")
        self.at += timedelta(seconds=seconds)


@given("a clock that moves only when slept")
def clock_moves_when_slept(ctx):
    ctx.wait_clock = Clock(ctx.now())


@when("the drill waits until it can run")
def waits(ctx):
    time.tzset()
    ctx.attempt(lambda: wait_until_ready(load(), ctx.server, sleep=ctx.wait_clock.sleep, now=ctx.wait_clock.now))
