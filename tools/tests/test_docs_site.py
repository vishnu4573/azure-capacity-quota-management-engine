"""Offline checks for the curated Zensical site."""

from __future__ import annotations

import re
import sys
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import docs_site


def _nav_paths(items: list[object]) -> list[str]:
    out: list[str] = []
    for item in items:
        assert isinstance(item, dict)
        for value in item.values():
            out.extend(_nav_paths(value) if isinstance(value, list) else [str(value)])
    return out


def test_sources_exist_and_links_resolve() -> None:
    plan = docs_site.plan_stage()
    assert plan.broken_links == []


def test_nav_matches_sources() -> None:
    cfg = tomllib.loads((docs_site.REPO_ROOT / "zensical.toml").read_text(encoding="utf-8"))
    nav = set(_nav_paths(cfg["project"]["nav"]))
    pages = {docs_site.staged_path(s) for s in (docs_site.HOME_SOURCE, *docs_site.SOURCES) if s.endswith(".md")}
    assert nav == pages


def test_collapsible_layout_is_standard_and_assets_are_staged() -> None:
    cfg = tomllib.loads((docs_site.REPO_ROOT / "zensical.toml").read_text(encoding="utf-8"))
    project = cfg["project"]
    stylesheet = "docs/assets/stylesheets/collapsible-layout.css"
    script = "docs/assets/javascripts/collapsible-layout.js"

    assert stylesheet in project["extra_css"]
    assert script in project["extra_javascript"]
    assert stylesheet in docs_site.SOURCES
    assert script in docs_site.SOURCES
    assert "navigation.sections" not in project["theme"]["features"]


def test_no_contributor_or_sensitive_files_staged() -> None:
    for src in docs_site.SOURCES:
        assert not src.startswith("cost-model/data/")
        assert not src.endswith((".yaml", ".yml", ".env"))
    assert "docs/README.md" not in docs_site.SOURCES
    assert "docs/zensical-page-management.md" not in docs_site.SOURCES


def test_rewrites_repo_link_and_flags_broken(tmp_path: Path) -> None:
    root = docs_site.REPO_ROOT
    staged = {"docs/design/gap17-end-user-guide.md"}
    url = docs_site.rewrite_link("../../deploy/samples/operatorconfig-default.yaml", next(iter(staged)), staged, root)
    assert url == f"{docs_site.REPO_URL}/blob/main/deploy/samples/operatorconfig-default.yaml"
    assert docs_site.rewrite_link("missing.md", next(iter(staged)), staged, root) is None


def test_mermaid_include_expands() -> None:
    src = "docs/diagrams/index.md"
    text, broken = docs_site.transform_markdown(
        (docs_site.REPO_ROOT / src).read_text(encoding="utf-8"), src, {src}, docs_site.REPO_ROOT
    )
    assert broken == []
    assert "<!-- include-mermaid:" not in text
    assert "```mermaid\nstateDiagram-v2" in text
    assert text.count("```mermaid\n") == len(list((docs_site.REPO_ROOT / "docs/diagrams").glob("*.mmd")))


def test_every_drawio_has_staged_mermaid_source() -> None:
    diagram_dir = docs_site.REPO_ROOT / "docs/diagrams"
    for drawio in diagram_dir.glob("*.drawio"):
        mermaid = drawio.with_suffix(".mmd")
        assert mermaid.is_file(), f"missing Mermaid companion for {drawio.name}"
        assert mermaid.relative_to(docs_site.REPO_ROOT).as_posix() in docs_site.SOURCES


def test_azure_mermaid_preserves_drawio_icon_urls() -> None:
    icon_re = re.compile(r"https://app\.diagrams\.net/img/lib/[^\s\"';<>]+\.svg")
    diagram_dir = docs_site.REPO_ROOT / "docs/diagrams"
    azure_sources = [drawio for drawio in diagram_dir.glob("*.drawio") if icon_re.search(drawio.read_text("utf-8"))]
    assert azure_sources
    for drawio in azure_sources:
        expected = set(icon_re.findall(drawio.read_text("utf-8")))
        mermaid = drawio.with_suffix(".mmd").read_text("utf-8")
        assert expected <= set(icon_re.findall(mermaid)), f"missing draw.io icon URL in {drawio.name}"


def test_dry_run_writes_nothing(tmp_path: Path) -> None:
    before = (docs_site.REPO_ROOT / docs_site.STAGING_DIR_NAME).exists()
    docs_site.stage(dry_run=True)
    assert (docs_site.REPO_ROOT / docs_site.STAGING_DIR_NAME).exists() == before
