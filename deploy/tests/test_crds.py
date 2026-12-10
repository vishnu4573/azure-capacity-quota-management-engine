"""Offline validation of the ACRME CRDs and samples.

What this covers without a cluster:
  * structural-schema basics required by apiextensions.k8s.io/v1 (every node typed, pruning only where intended);
  * OpenAPI validation of every sample (jsonschema, after stripping x-kubernetes-* extensions);
  * the CEL ``x-kubernetes-validations`` rules, via a Python emulation that must cover every rule in the CRDs;
  * the domainGroup enum stays in sync with the cost-model catalogue.

Server-side validation (``kubectl apply --dry-run=server``) still needs a Kubernetes >= 1.29 API server; see
docs/design/gap17-maintainer-guide.md.
"""

from __future__ import annotations

import copy
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import jsonschema
import pytest
import yaml

REPO = Path(__file__).resolve().parents[2]
CRD_DIR = REPO / "deploy" / "crds"
SAMPLE_DIR = REPO / "deploy" / "samples"
sys.path.insert(0, str(REPO / "cost-model" / "src"))

from acrme_cost_model.catalogue import ALL_DOMAINS  # noqa: E402

Obj = dict[str, Any]

# CEL rule text -> Python predicate (self, oldSelf or None). Every rule in the CRDs must appear here.
CEL_EMULATION: dict[str, Callable[[Any, Any], bool]] = {
    "self.failoverRegion != self.homeRegion": lambda s, _o: s.get("failoverRegion") != s.get("homeRegion"),
    "self == oldSelf": lambda s, o: o is None or s == o,
    "self.role != 'ClusterUami' || has(self.clusterId)": lambda s, _o: s["role"] != "ClusterUami" or "clusterId" in s,
    "self.metadata.name == 'default'": lambda s, _o: s["metadata"]["name"] == "default",
    "self.consumers.consumerWarnThreshold < self.consumers.hardConsumerLimit": lambda s, _o: (
        s["consumers"]["consumerWarnThreshold"] < s["consumers"]["hardConsumerLimit"]
    ),
    "self.retries.baseBackoffSeconds <= self.retries.maxBackoffSeconds": lambda s, _o: (
        s["retries"]["baseBackoffSeconds"] <= s["retries"]["maxBackoffSeconds"]
    ),
    "self.lock.renewSeconds < self.lock.lockTtlSeconds": lambda s, _o: (
        s["lock"]["renewSeconds"] < s["lock"]["lockTtlSeconds"]
    ),
}


def _load(path: Path) -> Obj:
    data = yaml.safe_load(path.read_text("utf-8"))
    assert isinstance(data, dict), path
    return data


CRDS: dict[str, Obj] = {_load(p)["spec"]["names"]["kind"]: _load(p) for p in sorted(CRD_DIR.glob("*.yaml"))}


def _schema(kind: str) -> Obj:
    versions = CRDS[kind]["spec"]["versions"]
    storage = [v for v in versions if v["storage"]]
    assert len(storage) == 1
    schema = storage[0]["schema"]["openAPIV3Schema"]
    assert isinstance(schema, dict)
    return schema


def _walk(node: Obj, path: str = "") -> Iterator[tuple[str, Obj]]:
    yield path, node
    for name, child in node.get("properties", {}).items():
        yield from _walk(child, f"{path}.{name}")
    if isinstance(node.get("items"), dict):
        yield from _walk(node["items"], f"{path}[]")
    if isinstance(node.get("additionalProperties"), dict):
        yield from _walk(node["additionalProperties"], f"{path}{{}}")


def _to_jsonschema(node: Any) -> Any:
    if isinstance(node, dict):
        return {k: _to_jsonschema(v) for k, v in node.items() if not k.startswith("x-kubernetes-")}
    if isinstance(node, list):
        return [_to_jsonschema(v) for v in node]
    return node


def _apply_defaults(node: Obj, value: Any) -> Any:
    if not isinstance(value, dict) or node.get("type") != "object":
        return value
    out = dict(value)
    for name, child in node.get("properties", {}).items():
        if name not in out and "default" in child:
            out[name] = copy.deepcopy(child["default"])
        if name in out:
            out[name] = _apply_defaults(child, out[name])
    return out


def _cel_errors(node: Obj, value: Any, old: Any) -> list[str]:
    errors: list[str] = []
    for rule in node.get("x-kubernetes-validations", []):
        if not CEL_EMULATION[rule["rule"]](value, old):
            errors.append(rule["message"])
    if isinstance(value, dict):
        for name, child in node.get("properties", {}).items():
            if name in value:
                old_child = old.get(name) if isinstance(old, dict) else None
                errors += _cel_errors(child, value[name], old_child)
    if isinstance(value, list) and isinstance(node.get("items"), dict):
        for item in value:
            errors += _cel_errors(node["items"], item, None)
    return errors


def admit(obj: Obj, old: Obj | None = None) -> list[str]:
    """Emulate API-server admission for one object: defaults -> OpenAPI -> CEL. Returns error messages."""
    schema = _schema(obj["kind"])
    defaulted = _apply_defaults(schema, obj)
    validator = jsonschema.Draft7Validator(_to_jsonschema(schema), format_checker=jsonschema.FormatChecker())
    errors = [e.message for e in validator.iter_errors(defaulted)]
    old_defaulted = _apply_defaults(schema, old) if old else None
    return errors + _cel_errors(schema, defaulted, old_defaulted)


# ---------------------------------------------------------------- structure


@pytest.mark.parametrize("kind", sorted(CRDS))
def test_crd_metadata_and_pinned_versions(kind: str) -> None:
    crd = CRDS[kind]
    assert crd["apiVersion"] == "apiextensions.k8s.io/v1"
    assert crd["spec"]["group"] == "capacity.acrme.io"
    assert crd["metadata"]["name"] == f"{crd['spec']['names']['plural']}.capacity.acrme.io"
    assert [v["name"] for v in crd["spec"]["versions"]] == ["v1alpha1"]
    assert crd["spec"]["versions"][0]["subresources"] == {"status": {}}


@pytest.mark.parametrize("kind", sorted(CRDS))
def test_schema_is_structural(kind: str) -> None:
    for path, node in _walk(_schema(kind)):
        if node.get("x-kubernetes-preserve-unknown-fields"):
            assert path == ".status.quota", f"unexpected preserve-unknown-fields at {path}"
            continue
        assert "type" in node, f"untyped schema node at {path or '<root>'}"


def test_every_cel_rule_is_emulated() -> None:
    rules = {
        r["rule"] for kind in CRDS for _p, n in _walk(_schema(kind)) for r in n.get("x-kubernetes-validations", [])
    }
    assert rules <= set(CEL_EMULATION), rules - set(CEL_EMULATION)


def test_domain_enum_matches_catalogue() -> None:
    enum = _schema("CRGPreRegistration")["properties"]["spec"]["properties"]["domainGroup"]["enum"]
    assert tuple(enum) == ALL_DOMAINS


# ---------------------------------------------------------------- samples


@pytest.mark.parametrize("sample", sorted(SAMPLE_DIR.glob("*.yaml")), ids=lambda p: p.name)
def test_samples_are_admitted(sample: Path) -> None:
    assert admit(_load(sample)) == []


def _prereg() -> Obj:
    return _load(SAMPLE_DIR / "crgpreregistration-shared.yaml")


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (lambda o: o["spec"].update(failoverRegion="eastus2"), "VR-04"),
        (
            lambda o: o["spec"].update(sharedPoolCrgId=o["spec"]["sharedPoolCrgId"].replace("shared", "nonprod")),
            "does not match",
        ),
        (lambda o: o["spec"].update(prodSubscriptionId="not-a-guid"), "does not match"),
        (lambda o: o["spec"].update(domainGroup="unknown"), "is not one of"),
        (lambda o: o["spec"]["consumerRoles"][0].pop("clusterId"), "ClusterUami entries"),
        (lambda o: o["spec"].pop("failoverRegion"), "is a required property"),
        (lambda o: o["spec"].update(desiredState="Paused"), "is not one of"),
    ],
    ids=["vr04", "env003-nonprod-crg", "bad-guid", "bad-domain", "uami-no-cluster", "missing-failover", "bad-state"],
)
def test_invalid_preregistrations_are_rejected(mutate: Callable[[Obj], Any], expected: str) -> None:
    obj = _prereg()
    mutate(obj)
    errors = admit(obj)
    assert any(expected in e for e in errors), errors


def test_drfloor_and_shared_tokens_both_accepted() -> None:
    obj = _prereg()
    obj["spec"]["sharedPoolCrgId"] = obj["spec"]["sharedPoolCrgId"].replace("-shared-", "-drfloor-")
    assert admit(obj) == []


def test_immutable_fields_on_update() -> None:
    old = _prereg()
    new = copy.deepcopy(old)
    new["spec"]["prodSubscriptionId"] = "99999999-9999-9999-9999-999999999999"
    assert "prodSubscriptionId is immutable" in admit(new, old)
    benign = copy.deepcopy(old)
    benign["spec"]["desiredState"] = "Deregistered"
    assert admit(benign, old) == []


def test_operator_config_defaults_match_design() -> None:
    cfg = {
        "apiVersion": "capacity.acrme.io/v1alpha1",
        "kind": "CRGPreRegistrationOperatorConfig",
        "metadata": {"name": "default"},
        "spec": {"preRegistration": {}},
    }
    assert admit(cfg) == []
    pre = _apply_defaults(_schema(str(cfg["kind"])), cfg)["spec"]["preRegistration"]
    assert pre["sharedPoolCrgType"] == "shared"
    assert pre["retries"] == {
        "baseBackoffSeconds": 15,
        "maxBackoffSeconds": 900,
        "maxRetries": 8,
        "maxEtagConflicts": 5,
    }
    assert pre["onboardingGateTimeoutMinutes"] == 120
    assert pre["freezeOnAcrmeStates"] == ["INCIDENT_HOLD"]


def test_operator_config_rules() -> None:
    cfg = _load(SAMPLE_DIR / "operatorconfig-default.yaml")
    renamed = copy.deepcopy(cfg)
    renamed["metadata"]["name"] = "other"
    assert any("singleton" in e for e in admit(renamed))
    inverted = copy.deepcopy(cfg)
    inverted["spec"]["preRegistration"]["consumers"]["consumerWarnThreshold"] = 100
    assert any("consumerWarnThreshold" in e for e in admit(inverted))
