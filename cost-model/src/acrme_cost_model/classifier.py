"""Subscription -> domain-group classifier and management-group helpers."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Final, Literal

from acrme_cost_model.catalogue import CANONICAL_DOMAINS, PLATFORM_DOMAIN, TOP_MANAGEMENT_GROUPS

ClassificationMethod = Literal["parsed", "fuzzy", "defaulted"]

FUZZY_ALIASES: Final[dict[str, tuple[str, ...]]] = {
    "execml": (r"\bexecution-ml\b", r"\bexec-ml\b", r"\beml\b"),
    "panalytics": (r"platform-analytics", r"\bplanalytics\b"),
    "returns": (r"returnsmanagement", r"returns-mgmt"),
    "planning": (r"\brplan\b", r"\blplan\b"),
}

PLATFORM_KEYWORDS: Final[tuple[str, ...]] = (
    "shared",
    "aks",
    "platform",
    "plat",
    "control",
    "core",
    "network",
    "edge",
    "security",
    "trafficmanager",
    "cloudops",
    "watchdog",
    "repo",
    "devops",
    "apim",
    "iam",
    "workflow",
    "infraauto",
    "saasauto",
)

_TOKEN_SPLIT: Final[re.Pattern[str]] = re.compile(r"[^a-z0-9]+")
_FUZZY_COMPILED: Final[tuple[tuple[str, re.Pattern[str]], ...]] = tuple(
    (dom, re.compile(pat)) for dom, pats in FUZZY_ALIASES.items() for pat in pats
)


@dataclass(frozen=True, slots=True)
class Classification:
    """Result of classifying one subscription name."""

    domain: str
    method: ClassificationMethod
    platform_keyword: bool = False

    @property
    def detailed_method(self) -> str:
        """Method label that separates platform-keyword matches from domain-token matches."""
        return "parsed (platform)" if self.platform_keyword else self.method


def classify_subscription(sub_name: str) -> Classification:
    """Classify a subscription name into one of the 19 domain groups.

    Order: exact canonical token -> fuzzy alias -> platform keyword token -> default to platform.
    """
    name_l = sub_name.lower()
    tokens = _TOKEN_SPLIT.split(name_l)
    for dom in CANONICAL_DOMAINS:
        if dom in tokens:
            return Classification(dom, "parsed")
    for dom, pattern in _FUZZY_COMPILED:
        if pattern.search(name_l):
            return Classification(dom, "fuzzy")
    for kw in PLATFORM_KEYWORDS:
        if kw in tokens:
            return Classification(PLATFORM_DOMAIN, "parsed", platform_keyword=True)
    return Classification(PLATFORM_DOMAIN, "defaulted")


def top_mg_from_ancestry(ancestry: object) -> str:
    """Return the top-level management group named in a ``management_group_ancestry`` JSON string."""
    text = str(ancestry)
    for name in TOP_MANAGEMENT_GROUPS:
        if f'"displayName":"{name}"' in text:
            return name
    return "Unknown"
