"""Minimal Azure Resource Manager client: pinned api-versions, bounded retries, long-running-operation polling.

Binding rule 1 (technical reason for REST instead of a CRD): the suite runs before and after any cluster
exists and must tear Azure down in a verified order even after a crash. Azure Service Operator would need a
long-lived credential Secret on the ephemeral kind cluster (no Workload Identity issuer there, rule 8), and
it does not expose raw ARM response headers (``ETag``, ``x-ms-request-id``) that the OQ evidence needs.

Binding rule 2 scope: this client runs under the operator's or CI's own credential through
``DefaultAzureCredential`` (``az login`` / Workload Identity). It is a test harness, not something the agent
runs; agent-driven live checks go through the Azure MCP server.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Final, Protocol
from urllib.parse import urlencode

from gap17_sandbox.config import RetrySettings
from gap17_sandbox.errors import OperationError
from gap17_sandbox.logs import JsonLogger
from gap17_sandbox.retry import Backoff, parse_retry_after

ARM_ENDPOINT: Final = "https://management.azure.com"
ARM_SCOPE: Final = "https://management.azure.com/.default"
RETRYABLE_STATUS: Final = frozenset({408, 429, 500, 502, 503, 504})
TERMINAL_OK: Final = frozenset({"succeeded"})
TERMINAL_BAD: Final = frozenset({"failed", "canceled", "cancelled"})


@dataclass(frozen=True)
class HttpResult:
    status: int
    headers: Mapping[str, str]
    body: bytes = b""

    def header(self, name: str) -> str | None:
        lowered = name.lower()
        for key, value in self.headers.items():
            if key.lower() == lowered:
                return value
        return None

    def json(self) -> dict[str, Any]:
        if not self.body:
            return {}
        try:
            value = json.loads(self.body)
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {"value": value}

    def error_code(self) -> str | None:
        err = self.json().get("error")
        if isinstance(err, dict) and isinstance(err.get("code"), str):
            return str(err["code"])
        return None

    def error_message(self) -> str:
        err = self.json().get("error")
        if isinstance(err, dict):
            return str(err.get("message", ""))[:500]
        return self.body[:300].decode("utf-8", "replace")


class TransportError(Exception):
    """Connection reset, DNS failure, timeout: always retryable."""


class Transport(Protocol):
    def send(self, method: str, url: str, headers: Mapping[str, str], body: bytes | None) -> HttpResult: ...


class ArmError(OperationError):
    def __init__(self, operation: str, result: HttpResult | None, message: str) -> None:
        self.operation = operation
        self.status = result.status if result else None
        self.code = result.error_code() if result else None
        self.request_id = result.header("x-ms-request-id") if result else None
        detail = f"{operation}: {message}"
        if result is not None:
            detail += f" (HTTP {result.status}, code={self.code}, x-ms-request-id={self.request_id})"
        super().__init__(detail)


@dataclass
class ArmClient:
    transport: Transport
    retry: RetrySettings
    log: JsonLogger
    sleep: Callable[[float], None] = time.sleep
    backoff: Backoff | None = None
    monotonic: Callable[[], float] = time.monotonic
    calls: list[tuple[str, str]] = field(default_factory=list)

    def __post_init__(self) -> None:
        self._backoff = self.backoff or Backoff(self.retry)

    # -- low level -------------------------------------------------------------------------------------------
    @staticmethod
    def url(path: str, api_version: str, query: Mapping[str, str] | None = None) -> str:
        if path.startswith("https://"):
            return path
        params = {"api-version": api_version, **(query or {})}
        return f"{ARM_ENDPOINT}{path}?{urlencode(params)}"

    def request(
        self,
        method: str,
        url: str,
        *,
        body: Mapping[str, Any] | None = None,
        headers: Mapping[str, str] | None = None,
        retry_codes: frozenset[str] = frozenset(),
        operation: str = "",
    ) -> HttpResult:
        """Send with bounded full-jitter retries on 408/429/5xx, transport errors and ``retry_codes``."""
        payload = json.dumps(body).encode("utf-8") if body is not None else None
        hdrs = {"Accept": "application/json", **(headers or {})}
        if payload is not None:
            hdrs["Content-Type"] = "application/json"
        op = operation or f"{method} {url.split('?', 1)[0].removeprefix(ARM_ENDPOINT)}"
        last: HttpResult | None = None
        for attempt in range(self.retry.max_attempts):
            self.calls.append((method, url))
            try:
                result = self.transport.send(method, url, hdrs, payload)
            except TransportError as exc:
                if attempt + 1 >= self.retry.max_attempts:
                    raise ArmError(op, None, f"transport error after {attempt + 1} attempts: {exc}") from exc
                delay = self._backoff.delay(attempt)
                self.log.warning("arm.retry", operation=op, attempt=attempt + 1, reason=str(exc), delay_s=delay)
                self.sleep(delay)
                continue
            last = result
            retryable = result.status in RETRYABLE_STATUS or (result.error_code() or "") in retry_codes
            if not retryable:
                return result
            if attempt + 1 >= self.retry.max_attempts:
                break
            delay = self._backoff.delay(attempt, parse_retry_after(result.header("Retry-After")))
            self.log.warning(
                "arm.retry",
                operation=op,
                attempt=attempt + 1,
                status=result.status,
                code=result.error_code(),
                request_id=result.header("x-ms-request-id"),
                delay_s=round(delay, 2),
            )
            self.sleep(delay)
        raise ArmError(op, last, f"gave up after {self.retry.max_attempts} attempts")

    # -- verbs -----------------------------------------------------------------------------------------------
    def get(self, path: str, api_version: str, query: Mapping[str, str] | None = None) -> HttpResult | None:
        """GET; ``None`` on 404. Any other non-2xx raises."""
        result = self.request("GET", self.url(path, api_version, query))
        if result.status == 404:
            return None
        if result.status >= 300:
            raise ArmError(f"GET {path}", result, "unexpected status")
        return result

    def list(self, path: str, api_version: str, query: Mapping[str, str] | None = None) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        url: str | None = self.url(path, api_version, query)
        while url:
            result = self.request("GET", url)
            if result.status >= 300:
                raise ArmError(f"LIST {path}", result, "unexpected status")
            page = result.json()
            items.extend(v for v in page.get("value", []) if isinstance(v, dict))
            next_link = page.get("nextLink")
            url = next_link if isinstance(next_link, str) and next_link else None
        return items

    def put(
        self,
        path: str,
        api_version: str,
        body: Mapping[str, Any],
        *,
        timeout_s: float,
        retry_codes: frozenset[str] = frozenset(),
        ok_codes: frozenset[str] = frozenset(),
    ) -> HttpResult:
        """PUT and wait for a terminal ``provisioningState``. Error codes in ``ok_codes`` are returned, not raised."""
        result = self.request("PUT", self.url(path, api_version), body=body, retry_codes=retry_codes)
        if result.status >= 300:
            if (result.error_code() or "") in ok_codes:
                return result
            raise ArmError(f"PUT {path}", result, result.error_message())
        self._await_async(f"PUT {path}", result, timeout_s)
        return self._await_provisioned(path, api_version, timeout_s) or result

    def post(self, path: str, api_version: str, body: Mapping[str, Any] | None = None) -> HttpResult:
        result = self.request("POST", self.url(path, api_version), body=body)
        if result.status >= 300:
            raise ArmError(f"POST {path}", result, result.error_message())
        return result

    def delete(self, path: str, api_version: str, *, timeout_s: float, verify: bool = True) -> bool:
        """DELETE and wait. Returns ``True`` if the resource is gone (404 counts as gone)."""
        result = self.request("DELETE", self.url(path, api_version))
        if result.status == 404 or result.status == 204:
            return True
        if result.status >= 300:
            raise ArmError(f"DELETE {path}", result, result.error_message())
        self._await_async(f"DELETE {path}", result, timeout_s)
        if not verify:
            return True
        return self._await_gone(path, api_version, timeout_s)

    # -- long-running operations -----------------------------------------------------------------------------
    def _poll_interval(self, result: HttpResult) -> float:
        hinted = parse_retry_after(result.header("Retry-After"))
        return min(hinted if hinted is not None else 10.0, self.retry.max_backoff_seconds)

    def _await_async(self, op: str, first: HttpResult, timeout_s: float) -> None:
        async_url = first.header("Azure-AsyncOperation")
        location = first.header("Location")
        if first.status not in (201, 202) or not (async_url or location):
            return
        deadline = self.monotonic() + timeout_s
        current = first
        while self.monotonic() < deadline:
            self.sleep(self._poll_interval(current))
            if async_url:
                current = self.request("GET", async_url, operation=f"poll {op}")
                status = str(current.json().get("status", "")).lower()
                if status in TERMINAL_OK:
                    return
                if status in TERMINAL_BAD:
                    raise ArmError(op, current, f"async operation {status}")
            elif location:
                current = self.request("GET", location, operation=f"poll {op}")
                if current.status == 202:
                    continue
                if current.status < 300 or current.status == 404:
                    return
                raise ArmError(op, current, "async operation failed")
        raise ArmError(op, current, f"timed out after {timeout_s:.0f}s")

    def _await_provisioned(self, path: str, api_version: str, timeout_s: float) -> HttpResult | None:
        deadline = self.monotonic() + timeout_s
        while True:
            current = self.get(path, api_version)
            if current is None:
                return None
            props = current.json().get("properties", {})
            state = str(props.get("provisioningState", "Succeeded")).lower() if isinstance(props, dict) else ""
            if state in TERMINAL_OK or state == "":
                return current
            if state in TERMINAL_BAD:
                raise ArmError(f"PUT {path}", current, f"provisioningState={state}")
            if self.monotonic() >= deadline:
                raise ArmError(f"PUT {path}", current, f"provisioningState={state} after {timeout_s:.0f}s")
            self.sleep(self._poll_interval(current))

    def _await_gone(self, path: str, api_version: str, timeout_s: float) -> bool:
        deadline = self.monotonic() + timeout_s
        while True:
            if self.get(path, api_version) is None:
                return True
            if self.monotonic() >= deadline:
                return False
            self.sleep(min(10.0, self.retry.max_backoff_seconds))


class AzureCoreTransport:
    """``Transport`` over azure-core with ``DefaultAzureCredential``; imported lazily so offline tests need no SDK.

    azure-core's own retry policy is left out on purpose: retries are owned by ``ArmClient`` so the bounds and
    the jitter formula are the same everywhere (rule 12).
    """

    def __init__(self, user_agent: str) -> None:
        try:
            from azure.core import PipelineClient
            from azure.core.pipeline.policies import RequestIdPolicy, UserAgentPolicy
            from azure.identity import DefaultAzureCredential
            from azure.mgmt.core.policies import ARMChallengeAuthenticationPolicy
        except ImportError as exc:  # pragma: no cover - exercised only on a misconfigured machine
            raise OperationError(
                "azure-identity / azure-core / azure-mgmt-core missing: pip install -r requirements-sandbox.txt"
            ) from exc
        self._credential = DefaultAzureCredential(exclude_interactive_browser_credential=True)
        self._client: Any = PipelineClient(
            ARM_ENDPOINT,
            policies=[
                RequestIdPolicy(),
                UserAgentPolicy(base_user_agent=user_agent),
                ARMChallengeAuthenticationPolicy(self._credential, ARM_SCOPE),
            ],
        )

    def send(self, method: str, url: str, headers: Mapping[str, str], body: bytes | None) -> HttpResult:
        from azure.core.exceptions import ServiceRequestError, ServiceResponseError
        from azure.core.rest import HttpRequest

        request = HttpRequest(method, url, headers=dict(headers), content=body)
        try:
            response = self._client.send_request(request, stream=False)
        except (ServiceRequestError, ServiceResponseError) as exc:
            raise TransportError(str(exc)) from exc
        return HttpResult(status=response.status_code, headers=dict(response.headers), body=response.content)
