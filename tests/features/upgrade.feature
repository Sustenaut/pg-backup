Feature: Trying a candidate image of the app on a restored copy
  upgrade-check restores the latest moment into the fixed namespace auth-upgrade, starts the app
  there with the image live runs and has the recorder read it, then with the candidate, which
  migrates the copy. It passes when nothing vanished or changed, the database is at the version
  the candidate says, and the candidate logs no error line the live image didn't. Whatever
  happens, it empties the namespace after.

  Background:
    Given a scratch directory
    And a file "backups/pg-backup.json" copied from "examples/pg-backup.json"
    And a file "backups/upgrade-app.json" copied from "examples/upgrade-app.json"
    And a healthy server
    And it is 2026-11-06 07:15 UTC
    And an empty auth-upgrade where the live app runs "ghcr.io/sustenaut/sustenaut-auth:live"

  Scenario: A candidate that migrates cleanly passes, and the namespace is emptied
    When upgrade-check tries "ghcr.io/sustenaut/sustenaut-auth:pr-abc"
    Then it succeeds
    And it prints a line matching "UPGRADE CHECK PASSED: ghcr.io/sustenaut/sustenaut-auth:live -> ghcr.io/sustenaut/sustenaut-auth:pr-abc, * s"
    And it prints a line matching "   the database migrated to 26.8.2"
    And it prints a line matching "   nothing vanished or changed"
    And "kubectl" was run with arguments matching "-n auth-upgrade create -f -"
    And "kubectl" was not run with arguments matching "create namespace*"
    And "kubectl" was run, in order, with arguments matching:
      """
      -n auth-upgrade get pods,secrets,configmaps -o name
      apply -f -
      -n auth-upgrade exec -i restore -- psql * -f -
      -n auth-upgrade apply -f -
      -n auth-upgrade apply -f -
      -n auth-upgrade wait --for=condition=Ready pod/app --timeout=20m
      -n auth-upgrade delete pod app --wait=true --timeout=5m
      -n auth-upgrade apply -f -
      -n auth-upgrade delete pod app --wait=true --timeout=5m
      -n auth-upgrade delete pods --all --ignore-not-found --wait=true --timeout=5m
      -n auth-upgrade delete secret auth-wal upgrade-run upgrade-records --ignore-not-found
      -n auth-upgrade delete configmap wal-google-credential --ignore-not-found
      """
    And "kubectl" read JSON with "spec.containers.0.image" equal to "ghcr.io/sustenaut/sustenaut-auth:live"
    And "kubectl" read JSON with "spec.containers.0.image" equal to "ghcr.io/sustenaut/sustenaut-auth:pr-abc"
    And "kubectl" read JSON with "spec.containers.0.env.1.value" equal to "jdbc:postgresql://10.42.0.5:5432/keycloak"
    And "kubectl" read JSON with "spec.initContainers.0.env.4.value" equal to "upgrade-after-tttt"
    And "kubectl" read JSON with "spec.containers.0.args.1" equal to "http://10.42.0.6:8080"
    And "kubectl" read JSON with "items.1.metadata.labels.pg-backup/role" equal to "restore"
    And "kubectl" was not run with arguments matching "*password*"
    And "kubectl" read input matching "alter user "keycloak" password '*';*"

  Scenario: The restore in the fixed namespace leaves its network and account to the repository
    When upgrade-check tries "ghcr.io/sustenaut/sustenaut-auth:pr-abc"
    Then it succeeds
    And "kubectl" read JSON with "items.0.kind" equal to "ConfigMap"
    And "kubectl" read JSON with "items.1.kind" equal to "Pod"

  Scenario: A namespace that isn't empty stops it before anything is made
    Given the server answers "*auth-upgrade get pods,secrets,configmaps -o name*" with:
      """
      pod/app
      configmap/kube-root-ca.crt
      """
    When upgrade-check tries "ghcr.io/sustenaut/sustenaut-auth:pr-abc"
    Then it is refused, saying "auth-upgrade isn't empty (pod/app): another run, or one that didn't clean up."
    And the refusal's "code" is "2"
    And "kubectl" was not run with arguments matching "*apply*"
    And "kubectl" was not run with arguments matching "*delete*"

  Scenario: Something that vanished fails it, with the recorder's own lines
    Given the server answers "*auth-upgrade logs compare*" with:
      """
      .family.clients[id=k-1]: gone
      1 vanished or changed
      """
    And the server answers "*get pod compare -o*exitCode*" with "1"
    When upgrade-check tries "ghcr.io/sustenaut/sustenaut-auth:pr-abc"
    Then the exit code is 1
    And it prints a line matching "   .family.clients*id=k-1*: gone"
    And it prints a line matching " - the recorder found something that vanished or changed (above)"
    And "kubectl" was run with arguments matching "-n auth-upgrade delete pods --all*"

  Scenario: Only error lines the live image didn't log on the same copy fail it
    Given the server answers "*auth-upgrade logs app --all-containers*" in turn:
      | log |
      | 2026-11-06 07:20:00,101 ERROR [org.trust] (main) can't fetch the trust list |
      | 2026-11-06 07:30:00,202 ERROR [org.trust] (executor-1) can't fetch the trust list\n2026-11-06 07:30:01,303 ERROR [org.migrate] (main) column gone |
    When upgrade-check tries "ghcr.io/sustenaut/sustenaut-auth:pr-abc"
    Then the exit code is 1
    And it prints a line matching " - 1 error line(s) the live image didn't log on the same copy:"
    And it prints a line matching "   ERROR *org.migrate* column gone"

  Scenario: A database the candidate didn't migrate fails it
    Given the server answers "*migration_model*" with "26.8.0"
    When upgrade-check tries "ghcr.io/sustenaut/sustenaut-auth:pr-abc"
    Then the exit code is 1
    And it prints a line matching " - the database is at 26.8.0, the candidate says 26.8.2"

  Scenario: A candidate that never gets ready fails it, and the namespace is still emptied
    Given the server fails "*wait --for=condition=Ready pod/app*" with "timed out"
    When upgrade-check tries "ghcr.io/sustenaut/sustenaut-auth:pr-abc"
    Then the exit code is 1
    And it prints a line matching " - the app with ghcr.io/sustenaut/sustenaut-auth:live didn't get ready in 20m*"
    And "kubectl" was run with arguments matching "-n auth-upgrade delete pods --all*"

  Scenario: A record that isn't JSON fails it, and is never printed
    Given the server answers "*auth-upgrade logs record-before*" with "liis@example.org {"
    When upgrade-check tries "ghcr.io/sustenaut/sustenaut-auth:pr-abc"
    Then the exit code is 1
    And it prints a line matching " - the recorder's reading of the app with ghcr.io/sustenaut/sustenaut-auth:live isn't JSON"
    And it prints no line matching "*liis@example.org*"

  Scenario: A recorder that can't read the app fails it
    Given the server answers "*get pod record-before -o*exitCode*" with "1"
    When upgrade-check tries "ghcr.io/sustenaut/sustenaut-auth:pr-abc"
    Then the exit code is 1
    And it prints a line matching " - the recorder couldn't read the app with ghcr.io/sustenaut/sustenaut-auth:live (exit 1)"

  Scenario: A recorder that never finishes fails it
    Given the server answers "*get pod record-before -o*status.phase*" with "Running"
    When upgrade-check tries "ghcr.io/sustenaut/sustenaut-auth:pr-abc"
    Then the exit code is 1
    And it prints a line matching " - pod record-before in auth-upgrade didn't finish in 15 minutes"

  Scenario: A comparison that can't run fails it
    Given the server answers "*get pod compare -o*exitCode*" with "2"
    When upgrade-check tries "ghcr.io/sustenaut/sustenaut-auth:pr-abc"
    Then the exit code is 1
    And it prints a line matching " - the recorder's comparison couldn't run (exit 2)"

  Scenario: A server that fails partway fails it, and the namespace is still emptied
    Given the server fails "*get pod app -o*podIP*" with "connection refused", saying "the server is gone"
    When upgrade-check tries "ghcr.io/sustenaut/sustenaut-auth:pr-abc"
    Then the exit code is 1
    And it prints a line matching " - connection refused"
    And "kubectl" was run with arguments matching "-n auth-upgrade delete pods --all*"

  Scenario: Ended by SIGTERM, it empties the namespace first, and says nothing of the candidate
    Given SIGTERM reaches it as the server runs "*get pod app -o*podIP*"
    When upgrade-check tries "ghcr.io/sustenaut/sustenaut-auth:pr-abc"
    Then it is refused, saying "ended by SIGTERM before it was done"
    And the refusal's "code" is "2"
    And "kubectl" was run, in order, with arguments matching:
      """
      -n auth-upgrade delete pods --all --ignore-not-found --wait=false
      -n auth-upgrade delete secret auth-wal upgrade-run upgrade-records --ignore-not-found
      -n auth-upgrade delete configmap wal-google-credential --ignore-not-found
      """

  Scenario: A SIGTERM while it empties the namespace doesn't stop it halfway
    Given SIGTERM reaches it as the server runs "*delete pods --all*"
    When upgrade-check tries "ghcr.io/sustenaut/sustenaut-auth:pr-abc"
    Then it succeeds
    And "kubectl" was run with arguments matching "-n auth-upgrade delete configmap wal-google-credential*"

  Scenario: The operation ended by SIGTERM is unknown
    Given SIGTERM reaches it as the server runs "*get pod app -o*podIP*"
    When the pg.database need runs the operation "upgrade-check" on "ghcr.io/sustenaut/sustenaut-auth:pr-abc"
    Then the result's "state" is "unknown"
    And the result's "summary" is "ended by SIGTERM before it was done"

  Scenario: An app pod with no address fails it
    Given the server answers "*get pod app -o*podIP*" with nothing
    When upgrade-check tries "ghcr.io/sustenaut/sustenaut-auth:pr-abc"
    Then the exit code is 1
    And it prints a line matching " - pod app in auth-upgrade has no address"

  Scenario: No base backup yet can't run it
    Given the server answers "*backup-list --json*" with nothing
    When upgrade-check tries "ghcr.io/sustenaut/sustenaut-auth:pr-abc"
    Then it is refused, saying "no base backup made before latest"
    And the refusal's "code" is "2"

  Scenario: A live app without the container can't run it
    Given the server answers "*-n auth get deployment keycloak -o*keycloak*" with nothing
    When upgrade-check tries "ghcr.io/sustenaut/sustenaut-auth:pr-abc"
    Then it is refused, saying "no container keycloak in deployment keycloak (namespace auth)"
    And the refusal's "code" is "2"

  Scenario: A missing pod file can't run it
    Given there is no file "backups/upgrade-app.json"
    When upgrade-check tries "ghcr.io/sustenaut/sustenaut-auth:pr-abc"
    Then it is refused, saying "can't read the app's pod backups/upgrade-app.json"
    And the refusal's "code" is "2"

  Scenario: Without an upgrade block there is nothing to try
    Given a file "backups/pg-backup.json" copied from "examples/pg-backup.json" without its upgrade block
    When upgrade-check tries "ghcr.io/sustenaut/sustenaut-auth:pr-abc"
    Then it is refused, saying "backups/pg-backup.json has no upgrade block: nothing says how to try a candidate"
    And the refusal's "code" is "2"

  Scenario: A candidate that isn't an image name is refused
    When upgrade-check tries "ghcr.io/sustenaut/x; rm -rf /"
    Then it is refused, saying "isn't an image name"
    And the refusal's "code" is "2"

  Scenario: In the cluster, kubectl runs here as the pod's ServiceAccount, without ssh
    Given a stand-in "kubectl" that prints "pod/app"
    And a stand-in "ssh"
    When kubectl runs in the cluster with "-n auth-upgrade get pods -o name"
    Then the result is:
      """
      pod/app

      """
    And "kubectl" was run with "-n auth-upgrade get pods -o name"
    And "ssh" was not run

  Scenario: In the cluster, a kubectl that fails is the server's error
    Given a stand-in "kubectl" that fails, saying "forbidden"
    When kubectl runs in the cluster with "-n auth get secret other"
    Then it is refused, saying "in the cluster: kubectl -n auth get secret … failed (1)"
    And the refusal's "__class__.__name__" is "ServerError"
    And the refusal's "output" is:
      """
      forbidden

      """

  Scenario: In the cluster, a kubectl that may fail gives what it printed
    Given a stand-in "kubectl" that fails, saying "forbidden"
    When kubectl runs in the cluster with "-n auth get secret other", unchecked
    Then the result is ""

  Scenario: In the cluster only kubectl runs, and nothing is piped
    When the cluster is asked to run "true"
    Then it is refused, saying "in the cluster only kubectl runs, not: true"
    When the cluster is asked to pipe one kubectl into another
    Then it is refused, saying "promote runs only from a terminal, never in the cluster"

  Scenario: The command line runs upgrade-check in the cluster
    Given a stand-in "kubectl" that prints "pod/app"
    And a stand-in "ssh"
    When pg-backup runs "upgrade-check --candidate ghcr.io/sustenaut/sustenaut-auth:pr-abc --in-cluster"
    Then the exit code is 2
    And stderr mentions "auth-upgrade isn't empty (pod/app)"
    And "ssh" was not run

  Scenario: The operation that passes is ready, with what a record of the run keeps
    Given the server answers "*get pod app -o*imageID*" with "ghcr.io/sustenaut/sustenaut-auth@sha256:aaaa"
    When the pg.database need runs the operation "upgrade-check" on "ghcr.io/sustenaut/sustenaut-auth:pr-abc"
    Then the result's "state" is "ready"
    And the result's "summary" matches "UPGRADE CHECK PASSED: ghcr.io/sustenaut/sustenaut-auth:live -> ghcr.io/sustenaut/sustenaut-auth:pr-abc, * s"
    And the result's "details" includes "fact: live ghcr.io/sustenaut/sustenaut-auth:live"
    And the result's "details" includes "fact: live_image_id ghcr.io/sustenaut/sustenaut-auth@sha256:aaaa"
    And the result's "details" includes "fact: candidate_image_id ghcr.io/sustenaut/sustenaut-auth@sha256:aaaa"
    And the result's "details" includes "fact: restored_at 2026-11-06T07:40:00Z"
    And the result's "details" includes "fact: backup base_2"
    And the result's "details" includes "fact: backup_time 2026-11-06T07:01:00Z"

  Scenario: The operation that fails is drift, each reason in its details
    Given the server answers "*get pod compare -o*exitCode*" with "1"
    When the pg.database need runs the operation "upgrade-check" on "ghcr.io/sustenaut/sustenaut-auth:pr-abc"
    Then the result's "state" is "drift"
    And the result's "summary" matches "UPGRADE CHECK FAILED: *"
    And the result's "details" includes " - the recorder found something that vanished or changed (above)"
    And the result's "details.0" matches "UPGRADE CHECK FAILED: *"
    And the result's "details.1" is " - the recorder found something that vanished or changed (above)"
    And the result's "details.2" is "== What the candidate changed"

  Scenario: The operation that can't run is unknown
    Given the server answers "*auth-upgrade get pods,secrets,configmaps -o name*" with "pod/app"
    When the pg.database need runs the operation "upgrade-check" on "ghcr.io/sustenaut/sustenaut-auth:pr-abc"
    Then the result's "state" is "unknown"
    And the result's "summary" matches "auth-upgrade isn't empty (pod/app)*"

  Scenario: A hole in the archive is not the candidate's fault, so the check can't run
    Given the server answers "*pg_last_wal_replay_lsn*" with "83886080|16777216|2026-11-06T06:58:00Z"
    When the pg.database need runs the operation "upgrade-check" on "ghcr.io/sustenaut/sustenaut-auth:pr-abc"
    Then the result's "state" is "unknown"
    And the result's "summary" matches "the archive has a hole: *"
    And "kubectl" was run with arguments matching "-n auth-upgrade delete pods --all*"

  Scenario: Segments that can't be listed are not the candidate's fault either
    Given the server answers "*wal-show --detailed-json*" with nothing
    When the pg.database need runs the operation "upgrade-check" on "ghcr.io/sustenaut/sustenaut-auth:pr-abc"
    Then the result's "state" is "unknown"
    And the result's "summary" matches "the archive's WAL segments couldn't be listed*"
    And "kubectl" was run with arguments matching "-n auth-upgrade delete pods --all*"

  Scenario: The check restores the archive of the slot that serves
    Given pg-backup.json has slots a (StatefulSet postgres, prefix keycloak) and b (StatefulSet postgres-b, prefix keycloak-b), the active one in ConfigMap "slot" under "active"
    And the server answers "*get configmap slot -o json*" with "{"data": {"active": "b"}}"
    And the server answers "*-n auth get deployment keycloak-b -o*" with "ghcr.io/sustenaut/sustenaut-auth:live-b"
    When the pg.database need runs the operation "upgrade-check" on "ghcr.io/sustenaut/sustenaut-auth:pr-abc"
    Then the result's "state" is "ready"
    And the result's "details" includes "fact: live ghcr.io/sustenaut/sustenaut-auth:live-b"
    And "kubectl" read JSON with "items.1.spec.containers.0.env.1.value" equal to "gs://sustenaut-auth-wal/keycloak-b"

  Scenario: An operation the need doesn't offer is unknown
    When the pg.database need runs the operation "promote" on "anything"
    Then the result's "state" is "unknown"
    And the result's "summary" is "pg.database has no operation promote"
