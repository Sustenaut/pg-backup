Feature: pg-backup's version
  The installed package's version is the one released, and the script a repository copies runs
  the release that repository sets.

  Background:
    Given a scratch directory

  Scenario: The script a repository copies names no release until one is set
    When a repository copies consumer/pg-backup and runs it
    Then the exit code is 2
    And stderr mentions "set version= in backups/pg-backup to a release"

  Scenario: Set to a release, it runs that release's wheel
    Given a stand-in "uvx" that prints "ran"
    When a repository copies consumer/pg-backup, sets it to "0.4.2", and runs it with "check"
    Then it succeeds
    And "uvx" was run with "--from https://github.com/Sustenaut/pg-backup/releases/download/v0.4.2/pg_backup-0.4.2-py3-none-any.whl pg-backup check"

  Scenario: The version is the installed package's, and unreleased from src/
    When pg-backup's version is read
    Then the result is "unreleased"

  Scenario: The program says its version
    Given the program under test is "pg-backup"
    When I run "pg-backup --version"
    Then it succeeds
    And it prints:
      """
      pg-backup unreleased
      """
