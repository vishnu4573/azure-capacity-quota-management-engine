"""Run context shared by bootstrap, test, report and teardown."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final

from gap17_sandbox import __version__
from gap17_sandbox.arm import ArmClient, AzureCoreTransport, HttpResult, Transport
from gap17_sandbox.config import SandboxConfig
from gap17_sandbox.kube import Runner, SubprocessRunner
from gap17_sandbox.logs import JsonLogger, redact
from gap17_sandbox.resources import Names
from gap17_sandbox.state import RunState

REPO_ROOT: Final = Path(__file__).resolve().parents[2]
_EVIDENCE_HEADERS: Final = ("etag", "x-ms-request-id", "x-ms-correlation-request-id", "date", "location")


@dataclass
class Context:
    cfg: SandboxConfig
    state: RunState
    run_dir: Path
    log: JsonLogger
    repo: Path = REPO_ROOT
    transport_factory: Callable[[], Transport] | None = None
    runner: Runner | None = None
    sleep: Callable[[float], None] = time.sleep
    monotonic: Callable[[], float] = time.monotonic
    _arm: ArmClient | None = field(default=None, init=False, repr=False)
    _evidence_seq: int = field(default=0, init=False, repr=False)

    @property
    def names(self) -> Names:
        return Names(self.cfg, self.state.run_id)

    @property
    def arm(self) -> ArmClient:
        """Created on first use, so ``--dry-run`` never builds a credential or touches the network."""
        if self._arm is None:
            factory = self.transport_factory or (lambda: AzureCoreTransport(f"acrme-gap17-sandbox/{__version__}"))
            self._arm = ArmClient(factory(), self.cfg.retry, self.log, sleep=self.sleep, monotonic=self.monotonic)
        return self._arm

    @property
    def proc(self) -> Runner:
        if self.runner is None:
            self.runner = SubprocessRunner(self.repo)
        return self.runner

    @property
    def tools_dir(self) -> Path:
        # Shared, checksum-verified binary cache; per-run evidence always lives in run_dir.
        return self.cfg.runs_dir / ".tools"

    @property
    def kubeconfig(self) -> Path:
        return self.run_dir / "kubeconfig"

    def evidence(self, kind: str, resource_id: str, result: HttpResult | None, **extra: Any) -> Path:
        """Save a redacted ARM response (body + tracing headers) as numbered evidence."""
        self._evidence_seq = len(list((self.run_dir / "evidence" / "azure").glob("*.json"))) + 1
        leaf = resource_id.rstrip("/").rsplit("/", 1)[-1] or kind
        path = self.run_dir / "evidence" / "azure" / f"{self._evidence_seq:02d}-{kind}-{leaf}.json"
        payload: dict[str, Any] = {"kind": kind, "resource_id": resource_id, **extra}
        if result is not None:
            payload["status"] = result.status
            payload["headers"] = {h: result.header(h) for h in _EVIDENCE_HEADERS if result.header(h) is not None}
            payload["body"] = result.json()
        path.write_text(json.dumps(redact(payload), indent=2, sort_keys=True) + "\n", "utf-8")
        return path
