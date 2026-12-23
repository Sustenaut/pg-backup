Feature: Only the active slot archives, for a service with two slots
  A service with an active and a standby PostgreSQL (Sustenaut/auth's two-slot deploy) names each
  instance's slot in PGBACKUP_SLOT and mounts the active slot's name at PGBACKUP_ACTIVE_FILE. The
  image's pgbackup-active says whether this instance is the active one; wal-push-active, the
  archive_command, pushes only then, and fails otherwise so PostgreSQL keeps the segment.

  Scenario Outline: Which instance is active
    Given PGBACKUP_SLOT is "<slot>" and the active file holds "<active>"
    When pgbackup-active runs
    Then it exits <code>

    Examples:
      | slot  | active  | code |
      | a     | a       | 0    |
      | b     | a       | 1    |
      | b     | b       | 0    |
      | (unset) | (none)  | 0    |
      | b     | (none)  | 1    |
      | (unset) | a     | 1    |
      | b     | (unreadable) | 1 |

  Scenario: The active slot pushes the segment with WAL-G
    Given PGBACKUP_SLOT is "a" and the active file holds "a"
    When wal-push-active runs for "pg_wal/000000010000000000000003"
    Then it exits 0
    And WAL-G was asked to "wal-push pg_wal/000000010000000000000003"

  Scenario: A standby keeps the segment and says why
    Given PGBACKUP_SLOT is "b" and the active file holds "a"
    When wal-push-active runs for "pg_wal/000000010000000000000003"
    Then it exits 1
    And WAL-G was asked nothing
    And it says "slot b is standby, keeping pg_wal/000000010000000000000003 until it is active"
