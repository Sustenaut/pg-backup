Feature: A two-slot service's standby is seeded with a whole copy of the active slot's database
  The image's pgbackup-seed runs in a Job beside both PostgreSQL instances (Sustenaut/auth's slot
  switch). Here psql, pg_dump, pg_restore and pg_isready are stand-ins that note what they were asked.

  Background:
    Given SEED_FROM is "postgres", SEED_TO is "postgres-b" and SEED_DATABASE is "keycloak"
    And SEED_TO_SLOT is "b" and the active file holds "a"

  Scenario: The copy makes the database again, copies it, and restores the instance's own rows empty
    Given SEED_EMPTY is "jgroups_ping"
    When pgbackup-seed copy runs
    Then it exits 0
    And it says "step: postgres-b is slot b, slot a serves", "step: postgres-b answers", "step: keycloak on postgres is 12 MB", "step: postgres-b has 10240 MiB free", "step: keycloak made again on postgres-b", "step: keycloak copied from postgres", "step: jgroups_ping restored empty" and "verdict: seeded keycloak on postgres-b from postgres (12 MB)"
    And postgres-b was asked to drop and make keycloak again before the restore, without force
    And pg_dump read keycloak on postgres without jgroups_ping's rows and pg_restore wrote it on postgres-b

  Scenario: Connections of a pod that is ending are waited for
    Given 1 connections to keycloak on postgres-b for the first 2 looks
    When pgbackup-seed copy runs
    Then it exits 0
    And it says "verdict: seeded keycloak on postgres-b from postgres"

  Scenario: Rows left in a table to empty fail the seed
    Given SEED_EMPTY is "jgroups_ping"
    And jgroups_ping still holds 1 row after the restore
    When pgbackup-seed copy runs
    Then it exits 1
    And it says "verdict: not seeded: jgroups_ping on postgres-b holds 1 row(s) after the restore"

  Scenario: The slot that serves is never seeded
    Given SEED_TO_SLOT is "a" and the active file holds "a"
    When pgbackup-seed copy runs
    Then it exits 1
    And it says "verdict: not seeded: postgres-b is slot a, which serves: a seed never writes it"
    And nothing was dropped

  Scenario: A serving slot that can't be read is never seeded
    Given SEED_TO_SLOT is "b" and the active file holds "(unreadable)"
    When pgbackup-seed copy runs
    Then it exits 1
    And it says "verdict: not seeded: can't read the serving slot"
    And nothing was dropped

  Scenario: Someone still connected to the target's database stops the seed
    Given 2 connections to keycloak on postgres-b and SEED_QUIET is "10"
    When pgbackup-seed copy runs
    Then it exits 1
    And it says "verdict: not seeded: 2 connection(s) to keycloak on postgres-b after 10 s: a standby has none, so nothing is dropped"
    And nothing was dropped

  Scenario: A table to empty that isn't in the source fails before anything is dropped
    Given SEED_EMPTY is "jgroups_ping"
    And the source has no table jgroups_ping
    When pgbackup-seed copy runs
    Then it exits 1
    And it says "verdict: not seeded: jgroups_ping is not in keycloak on postgres: SEED_EMPTY names a table that isn't there"
    And nothing was dropped

  Scenario: A disk with less than twice the database free fails before anything is dropped
    Given postgres-b has 20 MiB free
    When pgbackup-seed copy runs
    Then it exits 1
    And it says "verdict: not seeded: postgres-b has 20 MiB free, less than twice keycloak (12 MiB)"
    And nothing was dropped

  Scenario: A standby that never answers fails before anything is changed
    Given postgres-b never answers and SEED_WAIT is "10"
    When pgbackup-seed copy runs
    Then it exits 1
    And it says "verdict: not seeded: postgres-b did not answer in 10 s"
    And nothing was dropped

  Scenario: A failed restore fails the seed
    Given pg_restore fails
    When pgbackup-seed copy runs
    Then it exits 1
    And it says "verdict: not seeded: pg_dump from postgres into pg_restore on postgres-b failed (dump=0 restore=1): ERROR:  could not extend file: No space left on device"
    And nothing it says holds a row

  Scenario: A name that is not a plain name is refused
    Given SEED_EMPTY is "jgroups_ping;drop"
    When pgbackup-seed copy runs
    Then it exits 2
    And it says "SEED_EMPTY holds jgroups_ping;drop, not a plain table name"
    And nothing was dropped

  Scenario: Report prints one value from the copy
    Given SEED_REPORT is "select value from migration_model"
    When pgbackup-seed report runs
    Then it exits 0
    And it says "report: 26.8.2" and "verdict: reported"

  Scenario: The same instance on both sides is refused
    Given SEED_FROM is "postgres", SEED_TO is "postgres" and SEED_DATABASE is "keycloak"
    When pgbackup-seed copy runs
    Then it exits 2
