"""Steps for seed.feature: the image's pgbackup-seed, run as shell with stand-in PostgreSQL tools."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from pytest_bdd import given, parsers, scenarios, then, when

scenarios("seed.feature")

IMAGE = Path(__file__).resolve().parents[1] / "image"

# Each stand-in notes its arguments, one line, in ran.log; psql answers by what it is asked.
STAND_INS = {
    "pg_isready": 'echo "pg_isready $*" >> "$LOG"; [ ! -e "$BOX/never" ]',
    "pg_dump": 'echo "pg_dump $*" >> "$LOG"; echo dumped',
    "pg_restore": ('echo "pg_restore $*" >> "$LOG"; cat >/dev/null; [ ! -e "$BOX/restore-fails" ] || '
                   '{ printf "pg_restore: error: could not execute query: ERROR:  could not extend file: No space left on device\\n'
                   'DETAIL:  Key (email)=(liis@example.org)\\n" >&2; exit 1; }'),
    "psql": '''echo "psql $*" >> "$LOG"
case "$*" in
  *pg_size_pretty*) echo "12 MB" ;;
  *pg_database_size*) echo 12582912 ;;
  *"df -Pk"*) cat "$BOX/free" 2>/dev/null || echo 10485760 ;;
  *to_regclass*) if [ -e "$BOX/no-table" ]; then echo f; else echo t; fi ;;
  *pg_stat_activity*)
    n=$(cat "$BOX/looks" 2>/dev/null || echo 0); echo $((n + 1)) > "$BOX/looks"
    if [ -e "$BOX/connections" ] && { [ ! -e "$BOX/until" ] || [ "$n" -lt "$(cat "$BOX/until")" ]; }; then
      cat "$BOX/connections"
    else
      echo 0
    fi ;;
  *"count(*) from jgroups_ping"*) cat "$BOX/rows" 2>/dev/null || echo 0 ;;
  *migration_model*) echo 26.8.2 ;;
esac''',
    "sleep": 'true',
}


@pytest.fixture
def box(tmp_path):
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    shutil.copy(IMAGE / "pgbackup-seed.sh", bin_ / "pgbackup-seed")
    (bin_ / "pgbackup-seed").chmod(0o755)
    for name, body in STAND_INS.items():
        (bin_ / name).write_text(f"#!/bin/sh\n{body}\n")
        (bin_ / name).chmod(0o755)
    env = {"PATH": f"{bin_}:/usr/bin:/bin", "LOG": str(tmp_path / "ran.log"), "BOX": str(tmp_path),
           "PGUSER": "keycloak", "PGPASSWORD": "not-a-real-one"}
    return {"dir": tmp_path, "env": env, "ran": None}


def ran(box) -> list[str]:
    log = box["dir"] / "ran.log"
    return log.read_text().splitlines() if log.exists() else []


@given(parsers.parse('SEED_FROM is "{from_}", SEED_TO is "{to}" and SEED_DATABASE is "{db}"'))
def names(box, from_, to, db):
    box["env"].update(SEED_FROM=from_, SEED_TO=to, SEED_DATABASE=db)


@given(parsers.parse('SEED_TO_SLOT is "{slot}" and the active file holds "{active}"'))
def slot(box, slot, active):
    box["env"]["SEED_TO_SLOT"] = slot
    path = box["dir"] / "active"
    path.unlink(missing_ok=True)
    if active != "(unreadable)":
        path.write_text(active + "\n")
    box["env"]["PGBACKUP_ACTIVE_FILE"] = str(path)


@given(parsers.parse("jgroups_ping still holds {n:d} row after the restore"))
def rows(box, n):
    (box["dir"] / "rows").write_text(f"{n}\n")


@given(parsers.parse('{n:d} connections to keycloak on postgres-b and SEED_QUIET is "{quiet}"'))
def connections(box, n, quiet):
    (box["dir"] / "connections").write_text(f"{n}\n")
    box["env"]["SEED_QUIET"] = quiet


@given(parsers.parse("{n:d} connections to keycloak on postgres-b for the first {looks:d} looks"))
def connections_ending(box, n, looks):
    (box["dir"] / "connections").write_text(f"{n}\n")
    (box["dir"] / "until").write_text(f"{looks}\n")


@given(parsers.parse('SEED_EMPTY is "{tables}"'))
def empty(box, tables):
    box["env"]["SEED_EMPTY"] = tables


@given(parsers.parse('SEED_REPORT is "{sql}"'))
def report(box, sql):
    box["env"]["SEED_REPORT"] = sql


@given(parsers.parse("postgres-b has {mib:d} MiB free"))
def free(box, mib):
    (box["dir"] / "free").write_text(f"{mib * 1024}\n")


@given("the source has no table jgroups_ping")
def no_table(box):
    (box["dir"] / "no-table").touch()


@given(parsers.parse('postgres-b never answers and SEED_WAIT is "{seconds}"'))
def never(box, seconds):
    (box["dir"] / "never").touch()
    box["env"]["SEED_WAIT"] = seconds


@given("pg_restore fails")
def restore_fails(box):
    (box["dir"] / "restore-fails").touch()


@when(parsers.parse("pgbackup-seed {mode} runs"))
def runs(box, mode):
    box["ran"] = subprocess.run(["pgbackup-seed", mode], env=box["env"], capture_output=True, text=True, timeout=30)


@then(parsers.parse("it exits {code:d}"))
def exits(box, code):
    assert box["ran"].returncode == code, box["ran"]


@then(parsers.re(r'it says (?P<lines>".*")'))
def says(box, lines):
    said = (box["ran"].stdout + box["ran"].stderr).splitlines()
    at = 0
    for line in [p.strip('" ') for p in lines.replace('" and "', '", "').split('", "')]:
        found = next((i for i, s in enumerate(said) if i >= at and s.startswith(line)), None)
        assert found is not None, (line, said)
        at = found + 1
    assert "not-a-real-one" not in box["ran"].stdout + box["ran"].stderr


@then("postgres-b was asked to drop and make keycloak again before the restore, without force")
def remade(box):
    lines = ran(box)
    assert not any("force" in s for s in lines)
    drop = next(i for i, s in enumerate(lines) if 'drop database if exists "keycloak"' in s)
    assert "-h postgres-b -d postgres" in lines[drop] and 'create database "keycloak"' in lines[drop]
    assert drop < next(i for i, s in enumerate(lines) if s.startswith("pg_restore"))


@then("pg_dump read keycloak on postgres without jgroups_ping's rows and pg_restore wrote it on postgres-b")
def copied(box):
    lines = ran(box)
    assert "pg_dump -h postgres -d keycloak -Fc --exclude-table-data=*.jgroups_ping" in lines
    assert "pg_restore -h postgres-b -d keycloak --exit-on-error" in lines


@then("nothing it says holds a row")
def no_row(box):
    assert "liis@example.org" not in box["ran"].stdout + box["ran"].stderr


@then("nothing was dropped")
def nothing_dropped(box):
    assert not any("drop database" in s for s in ran(box))
