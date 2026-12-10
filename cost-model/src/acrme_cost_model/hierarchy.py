"""Parser for the indented management-group hierarchy export."""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from acrme_cost_model.classifier import ClassificationMethod, classify_subscription

_SUB_LINE: Final[re.Pattern[str]] = re.compile(r"^Subscription:\s+(.+?)\s+\[([0-9a-fA-F-]+)\]$")
_MG_SUFFIX: Final[re.Pattern[str]] = re.compile(r"\s+\[.*\]$")
#: Indent (spaces) of the top-level management groups below the tenant root.
TOP_MG_INDENT: Final[int] = 2


@dataclass(frozen=True, slots=True)
class HierarchySubscription:
    """A subscription found in the hierarchy export, with its classification."""

    subscription_id: str
    subscription_name: str
    management_group: str
    domain_group: str
    classification_method: ClassificationMethod
    detailed_method: str


def parse_hierarchy_lines(lines: Iterable[str]) -> list[HierarchySubscription]:
    """Parse hierarchy lines into classified subscriptions, preserving file order."""
    subs: list[HierarchySubscription] = []
    stack: list[tuple[int, str]] = []
    for line in lines:
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip(" "))
        text = line.strip()
        match = _SUB_LINE.match(text)
        if match:
            name, sub_id = match.group(1), match.group(2).lower()
            top_mg = next((n for lvl, n in stack if lvl == TOP_MG_INDENT), "Unknown")
            cls = classify_subscription(name)
            subs.append(
                HierarchySubscription(
                    subscription_id=sub_id,
                    subscription_name=name,
                    management_group=top_mg,
                    domain_group=cls.domain,
                    classification_method=cls.method,
                    detailed_method=cls.detailed_method,
                )
            )
            continue
        mg_name = _MG_SUFFIX.sub("", text)
        while stack and stack[-1][0] >= indent:
            stack.pop()
        stack.append((indent, mg_name))
    return subs


def parse_hierarchy_file(path: Path) -> list[HierarchySubscription]:
    """Parse the hierarchy export at ``path``."""
    with path.open("r", encoding="utf-8") as handle:
        return parse_hierarchy_lines(handle)
