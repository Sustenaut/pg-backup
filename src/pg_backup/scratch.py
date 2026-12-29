"""The fixed scratch namespace a repository's own manifests make: one run at a time restores into
it, and empties it after. upgrade-check and the drill as a job use it, and may share one."""

from __future__ import annotations

from .config import Config
from .restore import Stop
from .server import Server

RUN_SECRET = "upgrade-run"
RECORDS = "upgrade-records"
# Kubernetes puts this ConfigMap in every namespace; it is not a run's.
ALWAYS_THERE = {"configmap/kube-root-ca.crt"}


class Scratch:
    def __init__(self, config: Config, server: Server, namespace: str):
        self.config, self.server, self.ns = config, server, namespace

    def kubectl(self, *args: str, input: str | None = None, check: bool = True) -> str:
        return self.server.kubectl("-n", self.ns, *args, input=input, check=check)

    def leftovers(self) -> list[str]:
        names = self.kubectl("get", "pods,secrets,configmaps", "-o", "name").split()
        return sorted(name for name in names if name not in ALWAYS_THERE)

    def free_or_stop(self) -> None:
        left = self.leftovers()
        if left:
            raise Stop(2, f"{self.ns} isn't empty ({', '.join(left)}): another run, or one that didn't clean up. "
                          f"Look, then empty it: k3s kubectl -n {self.ns} delete pods --all")

    def empty(self, wait: bool = True) -> None:
        """Without wait, the pods are told to go and may take a moment more: a run that was ended
        has seconds before it is killed, and the Secrets have to go too."""
        wal = self.config.wal
        how = ("--wait=true", "--timeout=5m") if wait else ("--wait=false",)
        self.kubectl("delete", "pods", "--all", "--ignore-not-found", *how, check=False)
        self.kubectl("delete", "secret", wal["secret"], RUN_SECRET, RECORDS, "--ignore-not-found", check=False)
        self.kubectl("delete", "configmap", wal["credential"], "--ignore-not-found", check=False)
