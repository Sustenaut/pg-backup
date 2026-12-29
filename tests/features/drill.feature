Feature: The restore drill
  A drill restores the backup beside the live database, checks it, and says how it went.

  Background:
    Given a scratch directory
    And a file "backups/pg-backup.json" copied from "examples/pg-backup.json"
    And a healthy server
    And it is 2026-11-06 07:15 UTC

  Scenario: A drill restores to ten minutes ago and cleans up
    When the drill runs
    Then it succeeds
    And it prints a line matching "== Restoring to 2026-11-06 07:05:00+00 (07:05:00 UTC) into auth-restore-20261106071500"
    And it prints a line matching "DRILL PASSED 2026-11-06 07:15 UTC: restored to 2026-11-06 07:05:00 UTC in 15 s"
    And "kubectl" was run with "delete namespace auth-restore-20261106071500 --wait=false"

  Scenario: A slow restore fails
    Given the drill's restore takes 901 seconds
    When the drill runs
    Then the exit code is 1
    And it prints a line matching "DRILL FAILED 2026-11-06 07:15 UTC: took 901 s (the target is under 900 s)"

  Scenario: Too early is not run, and says when to retry
    Given the server answers "*backup-list --json*" with "[{"backup_name": "base_1", "time": "2026-11-06T07:08:00Z"}]"
    When the drill runs
    Then the exit code is 2
    And it prints a line matching "DRILL NOT RUN: no base backup before 2026-11-06 07:05:00 UTC yet; the oldest is from 07:08 UTC. Run it again after 07:19 UTC, or now with --wait."
    And "kubectl" was run with "delete namespace auth-restore-20261106071500 --wait=false"

  Scenario: Too early for a chosen moment asks for a later one
    When the drill runs to "2026-11-06 06:00:00+00"
    Then the exit code is 2
    And it prints a line matching "DRILL NOT RUN: the archive starts at 06:14 UTC, after 2026-11-06 06:00:00 UTC. Pick a moment after that with --to."

  Scenario: An empty archive is not run
    Given the server answers "*backup-list --json*" with nothing
    When the drill runs
    Then the exit code is 2
    And it prints a line matching "DRILL NOT RUN: the archive has no base backup yet*"

  Scenario: A server failure fails, and still cleans up
    Given the server fails "*backup-fetch*" with "fetch failed", saying "403"
    When the drill runs
    Then the exit code is 1
    And it prints a line matching "DRILL FAILED 2026-11-06 07:15 UTC: fetch failed"
    And it prints a line matching "403 (the target is under 900 s)"
    And "kubectl" was run with "delete namespace auth-restore-20261106071500 --wait=false"

  Scenario: Ended by SIGTERM, it deletes its namespace and says it isn't done
    Given SIGTERM reaches it as the server runs "*backup-fetch*"
    When the drill runs
    Then the exit code is 2
    And it prints a line matching "DRILL NOT DONE: ended by SIGTERM before it was done; its namespace is deleted. Run it again."
    And "kubectl" was run with "delete namespace auth-restore-20261106071500 --wait=false"

  Scenario: A latest drill
    When the drill runs to "latest"
    Then it succeeds
    And it prints a line matching "DRILL PASSED 2026-11-06 07:15 UTC: restored to latest in 15 s"

  Scenario: A namespace still on the old image is not run
    Given the server answers "*get statefulset postgres*" with "docker.io/library/postgres:16.14"
    And the server answers "*command -v wal-g*" with nothing
    When the drill runs
    Then the exit code is 2
    And it prints a line matching "DRILL NOT RUN: auth still runs docker.io/library/postgres:16.14, not pg-backup's image.*"
    And "kubectl" was run with "delete namespace auth-restore-20261106071500 --wait=false"

  Scenario: People read times in this machine's zone
    Given the environment sets "TZ" to "Europe/Tallinn"
    And the server answers "*backup-list --json*" with "[{"backup_name": "base_1", "time": "2026-11-06T07:08:00Z"}]"
    When the drill runs
    Then the exit code is 2
    And it prints a line matching "== Restoring to 2026-11-06 07:05:00+00 (09:05:00 EET) into *"
    And it prints a line matching "*the oldest is from 09:08 EET. Run it again after 09:19 EET, or now with --wait."

  Scenario: Wait returns once the first base backup is old enough
    Given a clock that moves only when slept
    And the server answers "*-c postgres -- sh -c *wal-g backup-list*" with "[{"backup_name": "b", "time": "2026-11-06T07:10:00Z"}]"
    When the drill waits until it can run
    Then it is not refused
    And it prints:
      """
      == Waiting for statefulset/postgres in auth to finish rolling out
         the first base backup is from 07:10:00 UTC; waiting until 07:21:00 UTC
      (slept 360.0 s)
      """
    And "kubectl" was run with "-n auth rollout status statefulset/postgres --timeout=10m"

  Scenario: Wait asks again while there is no base backup
    Given a clock that moves only when slept
    And the server answers "*-c postgres -- sh -c *wal-g backup-list*" in turn:
      | answer                                                  |
      |                                                         |
      | [{"backup_name": "b", "time": "2026-11-06T07:00:00Z"}] |
    When the drill waits until it can run
    Then it is not refused
    And it prints:
      """
      == Waiting for statefulset/postgres in auth to finish rolling out
         no base backup yet; asking again in a minute
      (slept 60 s)
      """

  Scenario: Wait gives up after forty minutes
    Given a clock that moves only when slept
    And the server answers "*-c postgres -- sh -c *wal-g backup-list*" with nothing
    When the drill waits until it can run
    Then it is refused, saying "no base backup old enough after 40 minutes: see the wal-g container's log"
    And the refusal's "__class__.__name__" is "Stop"

  Scenario: A drill to the latest moment fails when the archive has a hole
    Given the server answers "*pg_last_wal_replay_lsn*" with "83886080|16777216|2026-11-06T06:58:00Z"
    When the drill runs to "latest"
    Then the exit code is 1
    And it prints a line matching "DRILL FAILED *: the archive has a hole: its newest WAL segment is 000000010000000000000007, and the restore could read it only up to 2026-11-06T06:58:00Z*"

  Scenario: The drill as a job restores the latest moment in the repository's namespace, and empties it
    Given pg-backup.json has a drill block for "auth-upgrade"
    And "auth-upgrade" holds nothing of a run
    When the drill runs as a job, its restore taking 154 seconds
    Then it succeeds
    And it prints a line matching "   everything the archive has, until 2026-11-06T07:14:10Z"
    And it prints a line matching "DRILL PASSED: auth's newest backup restored and checked in 154 s"
    And "kubectl" was run with arguments matching "-n auth-upgrade delete pods --all*"
    And "kubectl" was run with arguments matching "-n auth-upgrade delete secret auth-wal*"
    And "kubectl" was not run with arguments matching "create namespace*"
    And "kubectl" was not run with arguments matching "-n auth exec*"

  Scenario Outline: What the archive's newest segment says of where the replay ended
    Given pg-backup.json has a drill block for "auth-upgrade"
    And "auth-upgrade" holds nothing of a run
    And the server answers "*pg_last_wal_replay_lsn*" with "<ended>|16777216|2026-11-06T07:14:10Z"
    When the drill runs as a job, its restore taking 154 seconds
    Then the exit code is <code>

    Examples:
      | ended     | code | where                                              |
      | 134217728 | 0    | the first byte after segment 7                     |
      | 117440600 | 0    | inside segment 7                                   |
      | 117440512 | 1    | the first byte of segment 7, which was not read    |
      | 83886080  | 1    | the first byte of segment 5: 5 is lost             |

  Scenario: The newest timeline's last segment is the archive's end
    Given pg-backup.json has a drill block for "auth-upgrade"
    And "auth-upgrade" holds nothing of a run
    And the server answers "*wal-show --detailed-json*" with "[{"id": 2, "end_segment": "000000020000000100000003"}, {"id": 1, "end_segment": "000000010000000100000009"}]"
    And the server answers "*pg_last_wal_replay_lsn*" with "4362076160|16777216|2026-11-06T07:14:10Z"
    When the drill runs as a job, its restore taking 154 seconds
    Then it succeeds

  Scenario: Nothing written after the base backup is said, and passes
    Given pg-backup.json has a drill block for "auth-upgrade"
    And "auth-upgrade" holds nothing of a run
    And the server answers "*pg_last_wal_replay_lsn*" with "134217728|16777216|"
    When the drill runs as a job, its restore taking 154 seconds
    Then it succeeds
    And it prints a line matching "   everything the archive has, until the base backup of 2026-11-06T07:01:00Z, and nothing was written after it"

  Scenario: An archive whose segments can't be listed fails, since nothing would say the copy is whole
    Given pg-backup.json has a drill block for "auth-upgrade"
    And "auth-upgrade" holds nothing of a run
    And the server answers "*wal-show --detailed-json*" with nothing
    When the drill runs as a job, its restore taking 154 seconds
    Then the exit code is 1
    And it prints a line matching "DRILL FAILED: the archive's WAL segments couldn't be listed*"

  Scenario: A slow restore fails the job too
    Given pg-backup.json has a drill block for "auth-upgrade"
    And "auth-upgrade" holds nothing of a run
    When the drill runs as a job, its restore taking 900 seconds
    Then the exit code is 1
    And it prints a line matching "DRILL FAILED: the restore took 900 s, and the target is under 900 s"

  Scenario: The operation that passes is ready, with the facts a record keeps
    Given pg-backup.json has a drill block for "auth-upgrade"
    And "auth-upgrade" holds nothing of a run
    When the pg.database need runs the operation "drill" on "latest"
    Then the result's "state" is "ready"
    And the result's "summary" matches "DRILL PASSED: auth's newest backup restored and checked in * s"
    And the result's "details" includes "fact: backup base_2"
    And the result's "details" includes "fact: backup_time 2026-11-06T07:01:00Z"
    And the result's "details" includes "fact: until 2026-11-06T07:14:10Z"

  Scenario: With nothing written after the base backup, the record has no last commit
    Given pg-backup.json has a drill block for "auth-upgrade"
    And "auth-upgrade" holds nothing of a run
    And the server answers "*pg_last_wal_replay_lsn*" with "134217728|16777216|"
    When the pg.database need runs the operation "drill" on "latest"
    Then the result's "state" is "ready"
    And no detail starts with "fact: until"

  Scenario: The operation works on the slot that serves, not on the one the need names
    Given pg-backup.json has a drill block for "auth-upgrade"
    And "auth-upgrade" holds nothing of a run
    And pg-backup.json has slots a (StatefulSet postgres, prefix keycloak) and b (StatefulSet postgres-b, prefix keycloak-b), the active one in ConfigMap "slot" under "active"
    And the server answers "*get configmap slot -o json*" with "{"data": {"active": "b"}}"
    When the pg.database need runs the operation "drill" on "latest"
    Then the result's "state" is "ready"
    And the result's "details" includes "fact: slot b"
    And "kubectl" was run with arguments matching "-n auth get statefulset postgres-b *"
    And "kubectl" read JSON with "items.1.spec.containers.0.env.1.value" equal to "gs://sustenaut-auth-wal/keycloak-b"

  Scenario: The operation can't run when nothing says which slot serves
    Given pg-backup.json has a drill block for "auth-upgrade"
    And "auth-upgrade" holds nothing of a run
    And pg-backup.json has slots a (StatefulSet postgres, prefix keycloak) and b (StatefulSet postgres-b, prefix keycloak-b), the active one in ConfigMap "slot" under "active"
    And the server answers "*get configmap slot -o json*" with "{"data": {}}"
    When the pg.database need runs the operation "drill" on "latest"
    Then the result's "state" is "unknown"
    And "kubectl" was not run with arguments matching "*apply*"

  Scenario: The operation that fails is drift, its reason first
    Given pg-backup.json has a drill block for "auth-upgrade"
    And "auth-upgrade" holds nothing of a run
    And the server fails "*backup-fetch*" with "fetch failed", saying "403"
    When the pg.database need runs the operation "drill" on "latest"
    Then the result's "state" is "drift"
    And the result's "summary" is "DRILL FAILED: fetch failed"
    And the result's "details.0" is "DRILL FAILED: fetch failed"
    And "kubectl" was run with arguments matching "-n auth-upgrade delete pods --all*"

  Scenario Outline: The operation that can't say either is unknown
    Given pg-backup.json has a drill block for "auth-upgrade"
    And "auth-upgrade" holds nothing of a run
    And the server answers "<asked>" with "<answer>"
    When the pg.database need runs the operation "drill" on "latest"
    Then the result's "state" is "unknown"
    And the result's "summary" matches "<said>"

    Examples:
      | asked                             | answer      | said                                    |
      | *get pods,secrets,configmaps*     | pod/restore | auth-upgrade isn't empty (pod/restore)* |
      | *command -v wal-g*                |             | *has no wal-g*                          |

  Scenario: The operation ended by SIGTERM is unknown, and the namespace is emptied
    Given pg-backup.json has a drill block for "auth-upgrade"
    And "auth-upgrade" holds nothing of a run
    And SIGTERM reaches it as the server runs "*backup-fetch*"
    When the pg.database need runs the operation "drill" on "latest"
    Then the result's "state" is "unknown"
    And the result's "summary" is "ended by SIGTERM before it was done"
    And "kubectl" was run with arguments matching "-n auth-upgrade delete pods --all --ignore-not-found --wait=false"

  Scenario: Without a drill block nothing says where, and nothing is made
    When the pg.database need runs the operation "drill" on "latest"
    Then the result's "state" is "unknown"
    And the result's "summary" is "backups/pg-backup.json has no drill block: nothing says where a drill may restore to"

  Scenario: The operation takes the latest moment alone
    Given pg-backup.json has a drill block for "auth-upgrade"
    When the pg.database need runs the operation "drill" on "2026-11-06 07:00:00+00"
    Then the result's "state" is "unknown"
    And the result's "summary" is "a drill here restores the latest moment: its address is latest"
