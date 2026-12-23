Feature: A database with two slots: each command works on one, the serving one unless named
  A service with an active database and a standby (Sustenaut/auth's two-slot deploy) lists both
  in pg-backup.json's slots, each with its StatefulSet, WAL-G prefix and app. restore, drill,
  clean, promote and upgrade-check work on the slot the live ConfigMap names, or the one
  --slot names, and say which. pg.database checks a slot's StatefulSet with that slot's settings.

  Background:
    Given a scratch directory
    And a file "backups/pg-backup.json" copied from "examples/pg-backup.json"
    And pg-backup.json has slots a (StatefulSet postgres, prefix keycloak) and b (StatefulSet postgres-b, prefix keycloak-b), the active one in ConfigMap "slot" under "active"
    And a healthy server

  Scenario: The slot the live ConfigMap names is the one worked on, and the command says so
    Given the server answers "*get configmap slot -o json*" with "{"data": {"active": "b\n"}}"
    When the slot is chosen with none named
    Then the result's "statefulset" is "postgres-b"
    And the result's "wal.prefix" is "keycloak-b"
    And the result's "app.deployment" is "keycloak-b"
    And the result's "app.selector" is "sustenaut.eu/slot=b"
    And the result's "slot" is "b"
    And it said "== Slot b, the one serving (ConfigMap slot; StatefulSet postgres-b, prefix keycloak-b)"

  Scenario: A slot named on the command line is worked on, whichever serves
    When the slot is chosen with "a" named
    Then the result's "statefulset" is "postgres"
    And the result's "wal.prefix" is "keycloak"
    And the result's "app.deployment" is "keycloak-a"
    And it said "== Slot a, as named (StatefulSet postgres, prefix keycloak)"
    And "kubectl" was not run with arguments matching "*configmap*"

  Scenario Outline: A ConfigMap that names no slot of the file stops the command
    Given the server answers "*get configmap slot -o json*" with "<answer>"
    When the slot is chosen with none named
    Then it is refused, saying:
      """
      ConfigMap slot in auth names no slot of pg-backup.json under active (<said>): name one with --slot
      """

    Examples:
      | answer                         | said    |
      | {"data": {"active": "c"}}      | c       |
      | {"data": {}}                   | nothing |
      | not json                       | nothing |

  Scenario: A slot the file doesn't have is refused
    When the slot is chosen with "c" named
    Then it is refused, saying:
      """
      no slot 'c' in pg-backup.json (its slots: a, b)
      """

  Scenario: Two slots may not share a prefix, so a standby never writes the active slot's archive
    Given pg-backup.json's "slots.each.1.prefix" is "keycloak"
    When pg-backup.json is loaded
    Then it is refused, saying:
      """
      two slots share a prefix
      """

  Scenario: pg.database checks a slot's StatefulSet with that slot's settings
    When pg-backup.json is read for the StatefulSet "postgres-b"
    Then the result's "slot" is "b"
    And the result's "wal.prefix" is "keycloak-b"

  Rule: Without slots there is one database, as before

    Background:
      Given pg-backup.json has no slots

    Scenario: No slot named, no slots: the file as it is
      When the slot is chosen with none named
      Then the result's "statefulset" is "postgres"
      And the result's "slot" is "null"

    Scenario: --slot with no slots in the file is refused
      When the slot is chosen with "a" named
      Then it is refused, saying:
        """
        --slot a: pg-backup.json has no slots, so there is one database
        """
