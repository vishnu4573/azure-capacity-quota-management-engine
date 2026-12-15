"""In-memory ARM and process fakes for the gap17_sandbox tests (no network, no Azure SDK, no kind)."""

from __future__ import annotations

import json
import re
import sys
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from gap17_sandbox.arm import HttpResult, TransportError
from gap17_sandbox.kube import Proc

SUB = "00000000-0000-0000-0000-0000000000aa"
CONSUMER = "00000000-0000-0000-0000-0000000000bb"


def raw_config(**azure: Any) -> dict[str, Any]:
    az: dict[str, Any] = {"provider_subscription_id": SUB, "consumer_subscription_id": CONSUMER, "location": "eastus2"}
    az.update(azure)
    return {
        "sandbox": {"run_prefix": "sbx", "ttl_hours": 8},
        "azure": az,
        "kubernetes": {"enabled": False},
        "retry": {"base_seconds": 1, "max_backoff_seconds": 4, "max_attempts": 3},
    }


def _ok(status: int, body: Any = None, headers: Mapping[str, str] | None = None) -> HttpResult:
    data = json.dumps(body).encode() if body is not None else b""
    return HttpResult(status, {"x-ms-request-id": str(uuid.uuid4()), **(headers or {})}, data)


def err(status: int, code: str, message: str = "") -> HttpResult:
    return _ok(status, {"error": {"code": code, "message": message or code}})


@dataclass
class FakeArm:
    """Tiny ARM: PUT stores, GET reads (404 when absent), DELETE removes, collection GETs list children."""

    store: dict[str, dict[str, Any]] = field(default_factory=dict)
    calls: list[tuple[str, str]] = field(default_factory=list)
    inject: dict[tuple[str, str], list[HttpResult | Exception]] = field(default_factory=dict)
    reject_conditions: str | None = None  # error code returned for conditioned role assignments
    undeletable: set[str] = field(default_factory=set)

    def key(self, path: str) -> str:
        return path.lower()

    def send(self, method: str, url: str, headers: Mapping[str, str], body: bytes | None) -> HttpResult:
        parsed = urlparse(url)
        path, query = parsed.path, parse_qs(parsed.query)
        self.calls.append((method, path))
        queue = self.inject.get((method, path))
        if queue:
            item = queue.pop(0)
            if isinstance(item, Exception):
                raise item
            return item
        if method == "GET":
            return self._get(path, query)
        if method == "PUT":
            return self._put(path, json.loads(body or b"{}"))
        if method == "DELETE":
            if self.key(path) in self.undeletable:
                return _ok(200)
            existed = self.store.pop(self.key(path), None)
            return _ok(200 if existed else 204)
        if method == "POST":
            return _ok(200)
        raise AssertionError(method)

    def _get(self, path: str, query: dict[str, list[str]]) -> HttpResult:
        if path.endswith("/providers/Microsoft.Compute"):
            return _ok(200, {"namespace": "Microsoft.Compute", "registrationState": "Registered"})
        obj = self.store.get(self.key(path))
        if obj is not None:
            return _ok(200, obj, {"ETag": f'W/"{obj.get("_rev", 1)}"'})
        items = self._list(path, query)
        if items is not None:
            return _ok(200, {"value": items})
        return err(404, "ResourceNotFound")

    def _list(self, path: str, query: dict[str, list[str]]) -> list[dict[str, Any]] | None:
        low = path.lower()
        if re.fullmatch(r"/subscriptions/[^/]+/resourcegroups", low):
            want = query.get("$filter", [""])[0]
            m = re.search(r"tagName eq '([^']+)' and tagValue eq '([^']+)'", want)
            out = [o for k, o in self.store.items() if re.fullmatch(low + r"/[^/]+", k)]
            if m:
                out = [o for o in out if (o.get("tags") or {}).get(m.group(1)) == m.group(2)]
            return out
        if low.endswith("/providers/microsoft.authorization/roledefinitions"):
            scope = low.rsplit("/providers/", 1)[0]
            return [
                o
                for k, o in self.store.items()
                if "/roledefinitions/" in k and scope in [s.lower() for s in o["properties"]["assignableScopes"]]
            ]
        children = [o for k, o in self.store.items() if re.fullmatch(re.escape(low) + r"/[^/]+", k)]
        known_collections = ("managedclusters", "capacityreservationgroups", "capacityreservations", "roleassignments")
        if children or low.rsplit("/", 1)[-1] in known_collections:
            return children
        return None

    def _put(self, path: str, body: dict[str, Any]) -> HttpResult:
        props = body.get("properties") or {}
        if "/roleassignments/" in path.lower() and props.get("condition") and self.reject_conditions:
            return err(400, self.reject_conditions, "conditions not supported")
        previous = self.store.get(self.key(path), {})
        obj = {**body, "id": path, "name": path.rsplit("/", 1)[-1], "_rev": previous.get("_rev", 0) + 1}
        obj["properties"] = {**props, "provisioningState": "Succeeded"}
        if "/userassignedidentities/" in path.lower():
            obj["properties"]["principalId"] = previous.get("properties", {}).get("principalId", str(uuid.uuid4()))
        self.store[self.key(path)] = obj
        return _ok(201 if not previous else 200, obj)

    def transport_error_once(self, method: str, path: str) -> None:
        self.inject.setdefault((method, path), []).append(TransportError("connection reset"))


@dataclass
class FakeRunner:
    """Records argv; simulates kind/kubectl/pytest. ``pytest_rc`` and ``junit`` drive the test tiers."""

    clusters: set[str] = field(default_factory=set)
    calls: list[list[str]] = field(default_factory=list)
    pytest_rc: int = 0
    junit: str = ""
    stdout: str = ""

    def run(self, argv: Sequence[str], *, env: Mapping[str, str] | None = None, timeout: float = 600) -> Proc:
        args = list(argv)
        self.calls.append(args)
        tool = Path(args[0]).name
        if tool == "kind":
            if args[1:3] == ["get", "clusters"]:
                return Proc(0, "\n".join(sorted(self.clusters)), "")
            if args[1:3] == ["create", "cluster"]:
                self.clusters.add(args[args.index("--name") + 1])
                return Proc(0, "", "")
            if args[1:3] == ["delete", "cluster"]:
                self.clusters.discard(args[args.index("--name") + 1])
                return Proc(0, "", "")
            return Proc(0, "", "")
        if "pytest" in args:
            junit = next(a.split("=", 1)[1] for a in args if a.startswith("--junitxml="))
            if self.junit:
                Path(junit).write_text(self.junit, "utf-8")
            return Proc(self.pytest_rc, self.stdout, "")
        return Proc(0, "ok", "")


def junit_xml(cases: list[tuple[str, str, str]]) -> str:
    """cases: (classname, name, outcome) with outcome passed|failed|skipped|error."""
    body = []
    for classname, name, outcome in cases:
        inner = {"passed": "", "failed": "<failure message='boom'/>", "skipped": "<skipped message='skip'/>"}.get(
            outcome, "<error message='err'/>"
        )
        body.append(f"<testcase classname='{classname}' name='{name}'>{inner}</testcase>")
    return f"<testsuites><testsuite name='pytest'>{''.join(body)}</testsuite></testsuites>"
