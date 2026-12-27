"""Steps for pg-backup's version, and the script a repository copies to run a release of it."""

import re
from pathlib import Path

import pg_backup
from pubtest.steps.programs import run_command
from pytest_bdd import parsers, scenarios, when

scenarios("version.feature")

ROOT = Path(__file__).resolve().parent.parent


def _copy(version=None):
    """consumer/pg-backup as backups/pg-backup, its one version= line set when given."""
    text = (ROOT / "consumer" / "pg-backup").read_text()
    if version:
        text, lines = re.subn(r"^version=$", f"version={version}", text, flags=re.M)
        assert lines == 1, "consumer/pg-backup has one empty version= line to set"
    copy = Path("backups/pg-backup")
    copy.parent.mkdir(exist_ok=True)
    copy.write_text(text)
    copy.chmod(0o755)


@when("a repository copies consumer/pg-backup and runs it")
def copied(pubtest_ctx):
    _copy()
    run_command(pubtest_ctx, "backups/pg-backup check", None)


@when(parsers.parse('a repository copies consumer/pg-backup, sets it to "{version}", and runs it with "{args}"'))
def copied_and_set(pubtest_ctx, version, args):
    _copy(version)
    run_command(pubtest_ctx, f"backups/pg-backup {args}", None)


@when("pg-backup's version is read")
def version_read(ctx):
    ctx.attempt(lambda: pg_backup.__version__)
