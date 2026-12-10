"""Run state: the ledger of everything a run created, saved after every change so teardown survives a crash."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final

from gap17_sandbox.errors import ConfigError

STATE_FILE: Final = "state.json"
SCHEMA_VERSION: Final = 1


@dataclass
class ResourceRecord:
    kind: str
    id: str
    api_version: str = ""
    created: bool = True  # False: adopted (already existed with this run's tag), never deleted unless swept
    subscription_id: str = ""
    extra: dict[str, str] = field(default_factory=dict)
    deleted: bool = False


@dataclass
class RunState:
    run_id: str
    created_at: str
    expires_at: str
    config: dict[str, Any] = field(default_factory=dict)
    resources: list[ResourceRecord] = field(default_factory=list)
    phases: dict[str, str] = field(default_factory=dict)
    outputs: dict[str, str] = field(default_factory=dict)
    probes: dict[str, Any] = field(default_factory=dict)
    schema_version: int = SCHEMA_VERSION
    path: Path | None = field(default=None, compare=False, repr=False)

    @classmethod
    def new(cls, run_id: str, ttl_hours: int, config: dict[str, Any], run_dir: Path) -> RunState:
        now = datetime.now(UTC)
        state = cls(
            run_id=run_id,
            created_at=now.isoformat(timespec="seconds"),
            expires_at=(now + timedelta(hours=ttl_hours)).isoformat(timespec="seconds"),
            config=config,
            path=run_dir / STATE_FILE,
        )
        state.save()
        return state

    @classmethod
    def load(cls, run_dir: Path) -> RunState:
        path = run_dir / STATE_FILE
        if not path.is_file():
            raise ConfigError(f"no run state at {path}; pass the run directory created by bootstrap")
        raw = json.loads(path.read_text("utf-8"))
        if raw.get("schema_version") != SCHEMA_VERSION:
            raise ConfigError(f"unsupported state schema {raw.get('schema_version')!r} in {path}")
        resources = [ResourceRecord(**r) for r in raw.pop("resources", [])]
        raw.pop("path", None)
        return cls(**raw, resources=resources, path=path)

    def save(self) -> None:
        if self.path is None:
            return
        data = asdict(self)
        data.pop("path")
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", "utf-8")
        os.replace(tmp, self.path)  # atomic: a crash never leaves a half-written ledger

    # -- ledger operations -----------------------------------------------------------------------------------
    def find(self, kind: str, resource_id: str) -> ResourceRecord | None:
        for record in self.resources:
            if record.kind == kind and record.id.lower() == resource_id.lower():
                return record
        return None

    def record(self, record: ResourceRecord) -> ResourceRecord:
        existing = self.find(record.kind, record.id)
        if existing is not None:
            existing.extra.update(record.extra)
            existing.deleted = False
            self.save()
            return existing
        self.resources.append(record)
        self.save()
        return record

    def mark_deleted(self, record: ResourceRecord) -> None:
        record.deleted = True
        self.save()

    def set_phase(self, phase: str, status: str) -> None:
        self.phases[phase] = status
        self.save()

    def live_resources(self) -> list[ResourceRecord]:
        return [r for r in self.resources if not r.deleted]


def create_run_dir(runs_dir: Path, run_id: str) -> Path:
    """Fresh per-run directory. Refuses to reuse an existing one so no earlier evidence is ever overwritten."""
    run_dir = runs_dir / run_id
    try:
        run_dir.mkdir(parents=True, exist_ok=False)
    except FileExistsError as exc:
        raise ConfigError(f"run directory already exists: {run_dir} (use --run-dir to resume it)") from exc
    for sub in ("evidence/azure", "evidence/kubernetes", "tests"):
        (run_dir / sub).mkdir(parents=True)
    return run_dir
