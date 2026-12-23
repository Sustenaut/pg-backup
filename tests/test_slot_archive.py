"""Steps for slot-archive.feature: the image's pgbackup-active and wal-push-active, run as shell."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

scenarios("slot-archive.feature")

IMAGE = Path(__file__).resolve().parents[1] / "image"


@pytest.fixture
def box(tmp_path):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    for script, name in (("pgbackup-active.sh", "pgbackup-active"), ("wal-push-active.sh", "wal-push-active")):
        shutil.copy(IMAGE / script, bin_ / name)
        (bin_ / name).chmod(0o755)
    log = tmp_path / "wal-g.log"
    (bin_ / "wal-g").write_text(f'#!/bin/sh\necho "$@" >> {log}\n')
    (bin_ / "wal-g").chmod(0o755)
    env = {"PATH": f"{bin_}:/usr/bin:/bin"}
    return {"dir": tmp_path, "env": env, "log": log, "ran": None}


@given(parsers.parse('PGBACKUP_SLOT is "{slot}" and the active file holds "{active}"'))
def slot_and_active(box, slot, active):
    if slot != "(unset)":
        box["env"]["PGBACKUP_SLOT"] = slot
    if active == "(none)":
        return
    path = box["dir"] / "active"
    if active != "(unreadable)":
        path.write_text(active + "\n")
    box["env"]["PGBACKUP_ACTIVE_FILE"] = str(path)


@when("pgbackup-active runs")
def active_runs(box):
    box["ran"] = subprocess.run(["pgbackup-active"], env=box["env"], capture_output=True, text=True)


@when(parsers.parse('wal-push-active runs for "{segment}"'))
def push_runs(box, segment):
    box["ran"] = subprocess.run(["wal-push-active", segment], env=box["env"], capture_output=True, text=True)


@then(parsers.parse("it exits {code:d}"))
def exits(box, code):
    assert box["ran"].returncode == code, box["ran"]


@then(parsers.parse('WAL-G was asked to "{args}"'))
def walg_asked(box, args):
    assert box["log"].read_text().splitlines() == [args]


@then("WAL-G was asked nothing")
def walg_nothing(box):
    assert not box["log"].exists()


@then(parsers.parse('it says "{text}"'))
def says(box, text):
    assert text in box["ran"].stderr
