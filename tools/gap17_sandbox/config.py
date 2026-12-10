"""Sandbox configuration: TOML file -> validated, immutable ``SandboxConfig``.

The file holds identifiers only (subscription IDs, region, SKU). Credentials never appear in it: the suite
authenticates with ``DefaultAzureCredential`` (``az login`` locally, Workload Identity in CI).
"""

from __future__ import annotations

import re
import secrets
import tomllib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Final

from gap17_sandbox.errors import ConfigError

GUID_RE: Final = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
RUN_ID_RE: Final = re.compile(r"^[a-z][a-z0-9]{5,23}$")
_REGION_RE: Final = re.compile(r"^[a-z][a-z0-9]{2,40}$")
_SKU_RE: Final = re.compile(r"^Standard_[A-Za-z0-9_]+$")
_IMAGE_RE: Final = re.compile(r"^kindest/node:v\d+\.\d+\.\d+@sha256:[0-9a-f]{64}$")

# kind v0.33.0 release notes: image built for that release, pinned by digest (binding rule 11).
DEFAULT_KIND_NODE_IMAGE: Final = (
    "kindest/node:v1.35.8@sha256:07b2536e30b803ed61d1677a79df6115f798ce64c80f9e22f6ed45afd09323c0"
)
DEFAULT_SKU: Final = "Standard_D2s_v5"
MAX_CAPACITY: Final = 10  # sandbox guard rail: reservations bill like running VMs


@dataclass(frozen=True)
class AzureSettings:
    provider_subscription_id: str
    location: str
    consumer_subscription_id: str | None = None
    zone: str | None = None
    sku: str = DEFAULT_SKU
    capacity: int = 1
    allow_writes: bool = True
    probe_abac: bool = True
    create_aks: bool = False
    poll_timeout_seconds: int = 1800


@dataclass(frozen=True)
class KubernetesSettings:
    enabled: bool = True
    node_image: str = DEFAULT_KIND_NODE_IMAGE
    install_tools: bool = False


@dataclass(frozen=True)
class RetrySettings:
    base_seconds: float = 2.0
    max_backoff_seconds: float = 60.0
    max_attempts: int = 6


@dataclass(frozen=True)
class SandboxConfig:
    azure: AzureSettings
    kubernetes: KubernetesSettings = field(default_factory=KubernetesSettings)
    retry: RetrySettings = field(default_factory=RetrySettings)
    run_prefix: str = "sbx"
    ttl_hours: int = 8
    runs_dir: Path = Path(".sandbox-runs")

    @property
    def sharing_enabled(self) -> bool:
        return self.azure.consumer_subscription_id is not None

    @property
    def workload_subscription_id(self) -> str:
        """Subscription that hosts consumer-side resources (AKS). Falls back to the provider subscription."""
        return self.azure.consumer_subscription_id or self.azure.provider_subscription_id


def new_run_id(prefix: str, now: datetime | None = None) -> str:
    """``<prefix><yymmddHHMM><4 hex>``: unique per run, valid in every Azure name the suite builds."""
    stamp = (now or datetime.now(UTC)).strftime("%y%m%d%H%M")
    return f"{prefix}{stamp}{secrets.token_hex(2)}"


def _section(raw: dict[str, Any], name: str) -> dict[str, Any]:
    value = raw.get(name, {})
    if not isinstance(value, dict):
        raise ConfigError(f"[{name}] must be a table")
    return value


def _opt_str(table: dict[str, Any], key: str) -> str | None:
    value = table.get(key)
    if value in (None, ""):
        return None
    if not isinstance(value, str):
        raise ConfigError(f"{key} must be a string")
    return value


def _bool(table: dict[str, Any], key: str, default: bool) -> bool:
    value = table.get(key, default)
    if not isinstance(value, bool):
        raise ConfigError(f"{key} must be true or false")
    return value


def _int(table: dict[str, Any], key: str, default: int) -> int:
    value = table.get(key, default)
    if not isinstance(value, int) or isinstance(value, bool):
        raise ConfigError(f"{key} must be an integer")
    return value


def _num(table: dict[str, Any], key: str, default: float) -> float:
    value = table.get(key, default)
    if not isinstance(value, int | float) or isinstance(value, bool):
        raise ConfigError(f"{key} must be a number")
    return float(value)


def parse_config(raw: dict[str, Any], *, base_dir: Path | None = None) -> SandboxConfig:
    """Validate a parsed TOML document. Every problem raises ``ConfigError`` (exit code 2)."""
    sandbox = _section(raw, "sandbox")
    az = _section(raw, "azure")
    kube = _section(raw, "kubernetes")
    retry = _section(raw, "retry")

    provider = _opt_str(az, "provider_subscription_id")
    if provider is None or not GUID_RE.match(provider):
        raise ConfigError("azure.provider_subscription_id must be a subscription GUID")
    consumer = _opt_str(az, "consumer_subscription_id")
    if consumer is not None and not GUID_RE.match(consumer):
        raise ConfigError("azure.consumer_subscription_id must be a subscription GUID or empty")
    if consumer is not None and consumer.lower() == provider.lower():
        raise ConfigError("azure.consumer_subscription_id must differ from the provider subscription (sharing)")
    location = _opt_str(az, "location")
    if location is None or not _REGION_RE.match(location):
        raise ConfigError("azure.location must be an Azure region name such as 'eastus2'")
    zone = _opt_str(az, "zone")
    if zone is not None and zone not in {"1", "2", "3"}:
        raise ConfigError("azure.zone must be '1', '2', '3' or empty (regional reservation)")
    sku = _opt_str(az, "sku") or DEFAULT_SKU
    if not _SKU_RE.match(sku):
        raise ConfigError("azure.sku must be a VM size such as 'Standard_D2s_v5'")
    capacity = _int(az, "capacity", 1)
    if not 1 <= capacity <= MAX_CAPACITY:
        raise ConfigError(f"azure.capacity must be between 1 and {MAX_CAPACITY}")
    poll_timeout = _int(az, "poll_timeout_seconds", 1800)
    if not 60 <= poll_timeout <= 7200:
        raise ConfigError("azure.poll_timeout_seconds must be between 60 and 7200")

    node_image = _opt_str(kube, "node_image") or DEFAULT_KIND_NODE_IMAGE
    if not _IMAGE_RE.match(node_image):
        raise ConfigError("kubernetes.node_image must be 'kindest/node:vX.Y.Z@sha256:<digest>' (pinned)")

    prefix = _opt_str(sandbox, "run_prefix") or "sbx"
    if not re.fullmatch(r"[a-z][a-z0-9]{1,5}", prefix):
        raise ConfigError("sandbox.run_prefix must be 2-6 lowercase letters/digits, starting with a letter")
    ttl = _int(sandbox, "ttl_hours", 8)
    if not 1 <= ttl <= 72:
        raise ConfigError("sandbox.ttl_hours must be between 1 and 72")
    runs_dir = Path(_opt_str(sandbox, "runs_dir") or ".sandbox-runs")
    if not runs_dir.is_absolute() and base_dir is not None:
        runs_dir = base_dir / runs_dir

    retry_settings = RetrySettings(
        base_seconds=_num(retry, "base_seconds", 2.0),
        max_backoff_seconds=_num(retry, "max_backoff_seconds", 60.0),
        max_attempts=_int(retry, "max_attempts", 6),
    )
    if not (0 < retry_settings.base_seconds <= retry_settings.max_backoff_seconds <= 600):
        raise ConfigError("retry: need 0 < base_seconds <= max_backoff_seconds <= 600")
    if not 1 <= retry_settings.max_attempts <= 12:
        raise ConfigError("retry.max_attempts must be between 1 and 12")

    return SandboxConfig(
        azure=AzureSettings(
            provider_subscription_id=provider.lower(),
            consumer_subscription_id=consumer.lower() if consumer else None,
            location=location,
            zone=zone,
            sku=sku,
            capacity=capacity,
            allow_writes=_bool(az, "allow_writes", True),
            probe_abac=_bool(az, "probe_abac", True),
            create_aks=_bool(az, "create_aks", False),
            poll_timeout_seconds=poll_timeout,
        ),
        kubernetes=KubernetesSettings(
            enabled=_bool(kube, "enabled", True),
            node_image=node_image,
            install_tools=_bool(kube, "install_tools", False),
        ),
        retry=retry_settings,
        run_prefix=prefix,
        ttl_hours=ttl,
        runs_dir=runs_dir,
    )


def load_config(path: Path) -> SandboxConfig:
    if not path.is_file():
        raise ConfigError(f"config file not found: {path}")
    try:
        raw = tomllib.loads(path.read_text("utf-8"))
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in {path}: {exc}") from exc
    return parse_config(raw, base_dir=Path.cwd())
