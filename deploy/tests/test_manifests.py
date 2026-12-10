"""Static checks for every manifest under deploy/ (Rule 10 / Rule 11 / design §6.1 RBAC table)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

DEPLOY = Path(__file__).resolve().parents[1]
PINNED_API_VERSIONS = {
    "apiextensions.k8s.io/v1",
    "rbac.authorization.k8s.io/v1",
    "v1",
    "capacity.acrme.io/v1alpha1",
    "kopf.dev/v1",
}


def _docs() -> list[tuple[Path, dict[str, Any]]]:
    out: list[tuple[Path, dict[str, Any]]] = []
    for path in sorted(DEPLOY.rglob("*.yaml")):
        out.extend((path, d) for d in yaml.safe_load_all(path.read_text(encoding="utf-8")) if d)
    return out


def _rules(kind: str, name: str) -> list[dict[str, Any]]:
    for _, doc in _docs():
        if doc["kind"] == kind and doc["metadata"]["name"] == name:
            return list(doc["rules"])
    raise AssertionError(f"{kind}/{name} not found")


def test_every_manifest_has_pinned_api_version_and_kind() -> None:
    docs = _docs()
    assert docs
    for path, doc in docs:
        assert doc.get("apiVersion") in PINNED_API_VERSIONS, f"{path}: {doc.get('apiVersion')}"
        assert doc.get("kind"), path
        assert doc.get("metadata", {}).get("name"), path


def test_only_the_controller_may_write_status() -> None:
    for _, doc in _docs():
        if doc["kind"] not in {"Role", "ClusterRole"}:
            continue
        for rule in doc["rules"]:
            if "crgpreregistrations/status" in rule["resources"]:
                assert doc["metadata"]["name"] == "crgpreregistration-controller"
            assert "*" not in rule["verbs"], doc["metadata"]["name"]
            assert "*" not in rule["resources"], doc["metadata"]["name"]


@pytest.mark.parametrize(
    ("role", "expected"),
    [
        ("crgpreregistration-writer", {"create", "get", "list", "watch", "patch", "delete"}),
        ("crgpreregistration-viewer", {"get", "list", "watch"}),
    ],
)
def test_role_verbs_match_design_table(role: str, expected: set[str]) -> None:
    rules = _rules("Role", role)
    assert len(rules) == 1
    assert set(rules[0]["verbs"]) == expected
    assert rules[0]["resources"] == ["crgpreregistrations"]


def test_controller_cannot_create_or_delete_registrations() -> None:
    spec_rule = next(
        r for r in _rules("Role", "crgpreregistration-controller") if r["resources"] == ["crgpreregistrations"]
    )
    assert not {"create", "delete", "update"} & set(spec_rule["verbs"])


def test_no_secret_material_in_manifests() -> None:
    for path in DEPLOY.rglob("*.yaml"):
        text = path.read_text(encoding="utf-8").lower()
        for marker in ("password", "clientsecret", "client_secret", "accountkey", "sharedaccesskey"):
            assert marker not in text, f"{path}: {marker}"
