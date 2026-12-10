"""Tests for retry/backoff, price selection and pagination, logging redaction and path checks."""

from __future__ import annotations

import io
import json
import logging
import random
import urllib.error
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from acrme_cost_model.catalogue import IN_SCOPE_REGIONS, PRICED_SKUS
from acrme_cost_model.logging_utils import REDACTED, JsonFormatter, configure_logging, redact, redact_text
from acrme_cost_model.paths import CostModelPaths, InputMissingError
from acrme_cost_model.prices import fetch_items, is_linux_payg_hourly_usd, missing_regions, select_prices
from acrme_cost_model.retry import RetryExhaustedError, RetryPolicy, call_with_retry, retry_after_seconds


def _http_error(code: int, retry_after: str | None = None) -> urllib.error.HTTPError:
    headers = Message()
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    return urllib.error.HTTPError("https://example.invalid", code, "err", headers, io.BytesIO(b""))


class _Flaky:
    def __init__(self, failures: list[BaseException]) -> None:
        self.failures = failures
        self.calls = 0

    def __call__(self) -> str:
        self.calls += 1
        if self.failures:
            raise self.failures.pop(0)
        return "ok"


def test_backoff_is_bounded_full_jitter() -> None:
    policy = RetryPolicy(max_attempts=10, base_delay_s=1.0, max_delay_s=8.0)
    rng = random.Random(7)
    for attempt in range(10):
        assert 0.0 <= policy.backoff(attempt, rng) <= min(8.0, 2**attempt)


def test_retry_succeeds_after_transient_errors() -> None:
    sleeps: list[float] = []
    func = _Flaky([_http_error(503), urllib.error.URLError("reset")])
    result = call_with_retry(func, RetryPolicy(max_attempts=3), sleep=sleeps.append, rng=random.Random(1))
    assert result == "ok"
    assert func.calls == 3
    assert len(sleeps) == 2


def test_retry_after_header_wins_but_is_capped() -> None:
    sleeps: list[float] = []
    func = _Flaky([_http_error(429, "5"), _http_error(429, "999")])
    call_with_retry(func, RetryPolicy(max_attempts=3, max_delay_s=60.0), sleep=sleeps.append)
    assert sleeps == [5.0, 60.0]


def test_non_retryable_error_is_raised_immediately() -> None:
    func = _Flaky([_http_error(404)])
    with pytest.raises(urllib.error.HTTPError):
        call_with_retry(func, RetryPolicy(), sleep=lambda _s: None)
    assert func.calls == 1


def test_retry_exhaustion_raises_with_context() -> None:
    func = _Flaky([_http_error(500)] * 3)
    with pytest.raises(RetryExhaustedError, match="gave up after 3 attempts"):
        call_with_retry(func, RetryPolicy(max_attempts=3), sleep=lambda _s: None)


def test_retry_after_parsing() -> None:
    assert retry_after_seconds(_http_error(429, "12")) == 12.0
    assert retry_after_seconds(_http_error(429)) is None
    assert retry_after_seconds(ValueError("x")) is None


def test_policy_validation() -> None:
    with pytest.raises(ValueError):
        RetryPolicy(max_attempts=0)
    with pytest.raises(ValueError):
        RetryPolicy(base_delay_s=10, max_delay_s=1)


def _item(region: str, price: float, **over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "armRegionName": region,
        "retailPrice": price,
        "productName": "Virtual Machines Dadsv5 Series",
        "skuName": "D8ads v5",
        "meterName": "D8ads v5",
        "currencyCode": "USD",
        "unitOfMeasure": "1 Hour",
        "meterId": "m",
        "effectiveStartDate": "2026-01-01T00:00:00Z",
    }
    base.update(over)
    return base


def test_linux_payg_filter() -> None:
    assert is_linux_payg_hourly_usd(_item("eastus2", 1.0))
    assert not is_linux_payg_hourly_usd(_item("eastus2", 1.0, productName="Virtual Machines Dadsv5 Series Windows"))
    assert not is_linux_payg_hourly_usd(_item("eastus2", 1.0, skuName="D8ads v5 Spot"))
    assert not is_linux_payg_hourly_usd(_item("eastus2", 1.0, meterName="D8ads v5 Low Priority"))
    assert not is_linux_payg_hourly_usd(_item("eastus2", 1.0, currencyCode="EUR"))


def test_select_prices_keeps_lowest_in_scope() -> None:
    chosen = select_prices([_item("eastus2", 0.5), _item("EastUS2", 0.4), _item("brazilsouth", 0.1)])
    assert set(chosen) == {"eastus2"}
    assert chosen["eastus2"]["retailPrice"] == 0.4


def test_fetch_items_follows_pagination() -> None:
    pages: dict[str, dict[str, Any]] = {
        "first": {"Items": [_item("eastus2", 1.0)], "NextPageLink": "https://p/2"},
        "https://p/2": {"Items": [_item("westus3", 1.0)], "NextPageLink": None},
    }
    seen: list[str] = []

    def fetch(url: str) -> dict[str, Any]:
        seen.append(url)
        return pages[url] if url in pages else pages["first"]

    items = fetch_items("Standard_D8ads_v5", fetch)
    assert len(items) == 2
    assert seen[0].startswith("https://prices.azure.com/api/retail/prices")


def test_missing_regions() -> None:
    complete = {sku: {r: {"retailPrice": 1.0} for r in IN_SCOPE_REGIONS} for sku in PRICED_SKUS}
    assert missing_regions(complete) == {}
    del complete[PRICED_SKUS[0]]["uaenorth"]
    assert missing_regions(complete) == {PRICED_SKUS[0]: ["uaenorth"]}


def test_redaction() -> None:
    assert redact({"client_secret": "abc", "nested": {"api_key": "k"}, "ok": 1}) == {
        "client_secret": REDACTED,
        "nested": {"api_key": REDACTED},
        "ok": 1,
    }
    text = redact_text("Authorization: Bearer eyJabc.def user@example.com https://x/y?sv=1&sig=zzz")
    assert "eyJabc" not in text
    assert "user@example.com" not in text
    assert "zzz" not in text


def test_json_log_lines_carry_correlation_id(capsys: pytest.CaptureFixture[str]) -> None:
    log = configure_logging("INFO", "corr-123")
    log.event("unit.test", token="not-a-real-value", count=2)  # noqa: S106 - redaction fixture
    line = capsys.readouterr().err.strip().splitlines()[-1]
    payload = json.loads(line)
    assert payload["correlation_id"] == "corr-123"
    assert payload["event"] == "unit.test"
    assert payload["token"] == REDACTED
    assert payload["count"] == 2


def test_json_formatter_handles_plain_records() -> None:
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "hello a@b.co", None, None)
    payload = json.loads(JsonFormatter().format(record))
    assert payload["event"] == f"hello {REDACTED}"


def test_paths_require_names_every_missing_file(tmp_path: Path) -> None:
    paths = CostModelPaths.resolve(tmp_path)
    with pytest.raises(InputMissingError) as info:
        paths.require(paths.by_subscription_csv, paths.hierarchy_txt)
    assert "azure-vm-sku-by-subscription.csv" in str(info.value)
    assert "azure-management-group-hierarchy.txt" in str(info.value)
