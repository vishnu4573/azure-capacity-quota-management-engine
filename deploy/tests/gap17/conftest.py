"""Fixtures for the GAP-17 suite.

Markers ``integration`` and ``azure_live`` are registered in the root ``pyproject.toml``; the opt-in flags
``--integration`` / ``--azure-live`` live in ``deploy/tests/conftest.py``. Every test that is not ``azure_live``
runs with the Azure SDK modules replaced by MagicMocks, so no offline test can reach Azure.
"""

from __future__ import annotations

import os
import sys
from collections.abc import Callable, Iterator
from unittest.mock import MagicMock

import pytest
import yaml

from .fakes import crg_response
from .helpers import CRD_PATH, Harness, Obj, build_harness, make_cr, make_spec, strip_k8s_extensions
from .model.arm import ArmResponse
from .model.reconciler import Registration

_AZURE_SDK_MODULES = ("azure", "azure.identity", "azure.mgmt", "azure.mgmt.compute", "azure.mgmt.authorization")


@pytest.fixture
def azure_mock(monkeypatch: pytest.MonkeyPatch) -> dict[str, MagicMock]:
    """Patch ``azure.mgmt.compute`` / ``azure.mgmt.authorization`` (and parents) with MagicMocks."""
    mocks = {name: MagicMock(name=name) for name in _AZURE_SDK_MODULES}
    for name, mock in mocks.items():
        monkeypatch.setitem(sys.modules, name, mock)
    return mocks


@pytest.fixture(autouse=True)
def _offline_unless_live(request: pytest.FixtureRequest) -> None:
    if "azure_live" not in request.keywords:
        request.getfixturevalue("azure_mock")


@pytest.fixture
def valid_spec() -> Obj:
    return make_spec()


@pytest.fixture
def valid_cr() -> Obj:
    return make_cr()


@pytest.fixture
def crg_response_factory() -> Callable[..., ArmResponse]:
    """``crg_response(subscription_ids, *, etag='W/"1"' | None, ...)``: CRG GET response with or without ETag."""
    return crg_response


@pytest.fixture
def crd_version_schema() -> Obj:
    """The v1alpha1 openAPIV3Schema with x-kubernetes-* extensions removed (for jsonschema)."""
    crd = yaml.safe_load(CRD_PATH.read_text("utf-8"))
    stripped = strip_k8s_extensions(crd["spec"]["versions"][0]["schema"]["openAPIV3Schema"])
    assert isinstance(stripped, dict)
    return stripped


@pytest.fixture
def harness_factory() -> Callable[..., Harness]:
    return build_harness


@pytest.fixture
def harness() -> Harness:
    return build_harness()


@pytest.fixture
def registration() -> Registration:
    return Registration(make_cr())


@pytest.fixture
def live_env() -> Iterator[dict[str, str]]:
    """Sandbox coordinates for azure_live tests; skips when unset. Holds IDs only, never credentials."""
    keys = ("ACRME_LIVE_SUBSCRIPTION_ID", "ACRME_LIVE_CRG_ID")
    missing = [k for k in keys if not os.environ.get(k)]
    if missing:
        pytest.skip(f"azure_live sandbox not configured: {', '.join(missing)}")
    yield {k: v for k, v in os.environ.items() if k.startswith("ACRME_LIVE_")}
