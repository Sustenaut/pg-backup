"""Which slot a command works on, for a database with two slots (pg-backup.json's slots).

A command names one with --slot, or works on the slot that serves, which the live cluster says:
the ConfigMap key slots.active names. Without slots in pg-backup.json there is one database,
and --slot is refused."""

from __future__ import annotations

import json
from typing import Callable

from .config import Config, ConfigError
from .server import Server


def choose(config: Config, server: Server, named: str | None, say: Callable[[str], None] = print) -> Config:
    if not config.slots:
        if named:
            raise ConfigError(f"--slot {named}: pg-backup.json has no slots, so there is one database")
        return config
    if named:
        chosen = config.for_slot(named)
        say(f"== Slot {named}, as named (StatefulSet {chosen.statefulset}, prefix {chosen.wal['prefix']})")
        return chosen
    where = config.slots["active"]
    answer = server.kubectl("-n", config.namespace, "get", "configmap", where["configmap"], "-o", "json")
    try:
        active = (json.loads(answer).get("data") or {}).get(where["key"], "").strip()
    except (ValueError, AttributeError):
        active = ""
    if active not in config.slot_names():
        raise ConfigError(f"ConfigMap {where['configmap']} in {config.namespace} names no slot of pg-backup.json "
                          f"under {where['key']} ({active or 'nothing'}): name one with --slot")
    chosen = config.for_slot(active)
    say(f"== Slot {active}, the one serving (ConfigMap {where['configmap']}; StatefulSet {chosen.statefulset}, "
        f"prefix {chosen.wal['prefix']})")
    return chosen
