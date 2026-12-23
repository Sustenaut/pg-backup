"""Steps for slots.feature: which slot a command works on."""

import dataclasses
import json
from pathlib import Path

from pytest_bdd import given, parsers, scenarios, then, when

from pg_backup.config import load
from pg_backup.slots import choose

scenarios("slots.feature")

FILE = Path("backups/pg-backup.json")


def _edit(change):
    data = json.loads(FILE.read_text())
    change(data)
    FILE.write_text(json.dumps(data))


@given("pg-backup.json has no slots")
def no_slots():
    _edit(lambda data: data.pop("slots", None))


@given(parsers.parse('pg-backup.json\'s "slots.each.{index:d}.prefix" is "{prefix}"'))
def slot_prefix(index, prefix):
    def change(data):
        data["slots"]["each"][index]["prefix"] = prefix
    _edit(change)


def _said(ctx):
    ctx.said = []
    return ctx.said.append


@when("the slot is chosen with none named")
def chosen_live(ctx):
    say = _said(ctx)
    ctx.attempt(lambda: dataclasses.asdict(choose(load(FILE), ctx.server, None, say)))


@when(parsers.parse('the slot is chosen with "{name}" named'))
def chosen_named(ctx, name):
    say = _said(ctx)
    ctx.attempt(lambda: dataclasses.asdict(choose(load(FILE), ctx.server, name, say)))


@when("pg-backup.json is loaded")
def loaded(ctx):
    ctx.attempt(lambda: load(FILE))


@when(parsers.parse('pg-backup.json is read for the StatefulSet "{statefulset}"'))
def read_for(ctx, statefulset):
    def read():
        config = load(FILE)
        return dataclasses.asdict(config.for_slot(config.slot_of(statefulset)))
    ctx.attempt(read)


@then(parsers.parse('it said "{line}"'))
def said(ctx, line):
    assert line in ctx.said, ctx.said
