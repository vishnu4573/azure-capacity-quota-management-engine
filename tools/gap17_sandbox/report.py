"""Report with evidence: results.json, report.md, report.html and a SHA256SUMS manifest over the run directory."""

from __future__ import annotations

import hashlib
import html
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from gap17_sandbox.context import Context
from gap17_sandbox.tiers import TierResult

# Which tier answers each open question for real (design §13). OQ-06 has no live dimension.
OQ_TABLE: Final[dict[str, tuple[str, str, str | None]]] = {
    "OQ-01": ("test_oq01", "Does ARM return and honour ETag / If-Match on CRG PUT?", "azure_live"),
    "OQ-02": ("test_oq02", "Contributor vs CRG-AKS-Associate for the cluster UAMI", "azure_live"),
    "OQ-03": ("test_oq03", "ABAC-constrained delegation for the CPO identity", "azure_live"),
    "OQ-04": ("test_oq04", "Shared vs per-domain deployment identity (CRD rejects empty principalId)", "integration"),
    "OQ-06": ("test_oq06", "2-region geos, ME cross-geo DR", None),
}
_SUMS: Final = "SHA256SUMS"


@dataclass(frozen=True)
class OqVerdict:
    oq: str
    question: str
    verdict: str  # ANSWERED | OFFLINE-ONLY | INCONCLUSIVE | FAILED
    counts: dict[str, dict[str, int]]
    evidence: list[str]


def _cases_for(results: list[TierResult], module: str) -> dict[str, dict[str, int]]:
    per_tier: dict[str, dict[str, int]] = {}
    for r in results:
        counts = {"passed": 0, "failed": 0, "error": 0, "skipped": 0}
        for c in r.cases:
            if module in c.classname:
                counts[c.outcome] = counts.get(c.outcome, 0) + 1
        if any(counts.values()):
            per_tier[r.tier] = counts
    return per_tier


def oq_verdicts(results: list[TierResult], probes: dict[str, Any]) -> list[OqVerdict]:
    verdicts: list[OqVerdict] = []
    lines = {oq: text for r in results for oq, text in r.oq_lines.items()}
    for oq, (module, question, live_tier) in OQ_TABLE.items():
        counts = _cases_for(results, module)
        evidence = [f"test output: {t}" for t in lines.get(oq, [])]
        if oq == "OQ-01" and "crg_get_etag" in probes:
            evidence.append(f"bootstrap CRG GET ETag header: {probes['crg_get_etag']!r}")
        if oq == "OQ-02" and "oq02_aks_association" in probes:
            evidence.append(f"AKS node pool association with Contributor: {probes['oq02_aks_association']}")
        if oq == "OQ-03" and "oq03_abac" in probes:
            p = probes["oq03_abac"]
            evidence.append(
                f"ABAC condition accepted={p.get('accepted')} code={p.get('code')} status={p.get('status')}"
            )
        if any(c["failed"] or c["error"] for c in counts.values()):
            verdict = "FAILED"
        elif live_tier is None:
            verdict = "OFFLINE-ONLY" if counts.get("offline", {}).get("passed") else "INCONCLUSIVE"
        elif counts.get(live_tier, {}).get("passed"):
            verdict = "ANSWERED"
        else:
            verdict = "INCONCLUSIVE"
        verdicts.append(OqVerdict(oq, question, verdict, counts, evidence))
    return verdicts


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _evidence_files(run_dir: Path) -> list[Path]:
    skip = {_SUMS, "kubeconfig"}  # kubeconfig holds a client key: never hashed into the evidence set
    return sorted(p for p in run_dir.rglob("*") if p.is_file() and p.name not in skip and not p.name.endswith(".tmp"))


def build_results(ctx: Context, results: list[TierResult]) -> dict[str, Any]:
    st = ctx.state
    verdicts = oq_verdicts(results, st.probes)
    return {
        "run_id": st.run_id,
        "created_at": st.created_at,
        "expires_at": st.expires_at,
        "config": st.config,
        "phases": st.phases,
        "tiers": [r.to_dict() for r in results],
        "open_questions": [v.__dict__ for v in verdicts],
        "probes": {k: v for k, v in st.probes.items() if k != "tiers"},
        "resources": [r.__dict__ for r in st.resources],
        "teardown": st.probes.get("teardown"),
    }


def _md_table(headers: list[str], rows: list[list[str]]) -> list[str]:
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    out += ["| " + " | ".join(c.replace("|", "\\|").replace("\n", " ") for c in row) + " |" for row in rows]
    return out


def render_markdown(data: dict[str, Any], evidence: list[tuple[str, str]]) -> str:
    cfg = data["config"].get("azure", {})
    md = [f"# GAP-17 sandbox run `{data['run_id']}`", ""]
    md += [f"Created {data['created_at']} - resources tagged to expire {data['expires_at']}.", ""]
    md += ["## Summary", ""]
    md += _md_table(["Phase", "Status"], [[k, str(v)] for k, v in data["phases"].items() if ":" not in k])
    md += ["", "## Open questions", ""]
    rows = []
    for v in data["open_questions"]:
        counts = "; ".join(
            f"{t}: {c['passed']}P/{c['failed']}F/{c['error']}E/{c['skipped']}S" for t, c in v["counts"].items()
        )
        rows.append([v["oq"], v["question"], f"**{v['verdict']}**", counts or "-", "<br>".join(v["evidence"]) or "-"])
    md += _md_table(["OQ", "Question", "Verdict", "Tests (P/F/E/S)", "Evidence"], rows)
    md += ["", "## Test tiers", ""]
    rows = []
    for t in data["tiers"]:
        c = t["counts"]
        status = "skipped: " + t["skipped_reason"] if t["skipped_reason"] else ("ok" if t["ok"] else "FAILED")
        rows.append(
            [
                t["tier"],
                status,
                str(t["exit_code"]),
                str(c["passed"]),
                str(c["failed"]),
                str(c["error"]),
                str(c["skipped"]),
            ]
        )
    md += _md_table(["Tier", "Status", "Exit", "Passed", "Failed", "Errors", "Skipped"], rows)
    failing = [(t["tier"], c) for t in data["tiers"] for c in t["cases"] if c["outcome"] in ("failed", "error")]
    if failing:
        md += ["", "### Failing tests", ""]
        md += _md_table(
            ["Tier", "Test", "Message"], [[t, f"{c['classname']}::{c['name']}", c["message"]] for t, c in failing]
        )
    md += ["", "## Azure resources", ""]
    md += _md_table(
        ["Kind", "ID", "Created by run", "Deleted"],
        [[r["kind"], f"`{r['id']}`", str(r["created"]), str(r["deleted"])] for r in data["resources"]],
    )
    if data.get("teardown"):
        md += ["", "## Teardown", ""]
        md += _md_table(
            ["Kind", "ID", "Result", "Detail"],
            [[o["kind"], f"`{o['id']}`", o["result"], o["detail"]] for o in data["teardown"]],
        )
    md += ["", "## Cost note", ""]
    md += [
        f"The capacity reservation ({cfg.get('sku', 'Standard_D2s_v5')} x {cfg.get('capacity', 1)} in "
        f"{cfg.get('location')}) is billed at the "
        "pay-as-you-go VM rate from creation to deletion, whether or not a VM uses it."
        + (
            " An AKS cluster with a system pool and a CRG-associated user pool was also created."
            if cfg.get("create_aks")
            else ""
        ),
        "",
        "## Evidence index",
        "",
    ]
    md += _md_table(["File", "SHA-256"], [[f"`{name}`", digest] for name, digest in evidence])
    md += ["", f"Verify integrity with `sha256sum -c {_SUMS}` inside the run directory.", ""]
    return "\n".join(md)


def render_html(markdown_text: str, run_id: str) -> str:
    """Self-contained HTML (no external assets): the Markdown report in a readable, escaped layout."""
    body: list[str] = []
    in_table = False
    for line in markdown_text.splitlines():
        if line.startswith("|"):
            cells = [c.strip() for c in line.strip("|").split(" | ")]
            if set(line) <= {"|", "-"}:
                continue
            tag = "th" if not in_table else "td"
            if not in_table:
                body.append("<table>")
                in_table = True
            body.append("<tr>" + "".join(f"<{tag}>{_inline(c)}</{tag}>" for c in cells) + "</tr>")
            continue
        if in_table:
            body.append("</table>")
            in_table = False
        if line.startswith("### "):
            body.append(f"<h3>{_inline(line[4:])}</h3>")
        elif line.startswith("## "):
            body.append(f"<h2>{_inline(line[3:])}</h2>")
        elif line.startswith("# "):
            body.append(f"<h1>{_inline(line[2:])}</h1>")
        elif line.strip():
            body.append(f"<p>{_inline(line)}</p>")
    if in_table:
        body.append("</table>")
    style = (
        "body{font-family:system-ui,sans-serif;margin:2rem;max-width:1200px}table{border-collapse:collapse;"
        "margin:1rem 0;width:100%}th,td{border:1px solid #ccc;padding:4px 8px;font-size:13px;vertical-align:top;"
        "word-break:break-all}th{background:#f3f3f3}code{background:#f6f6f6;padding:0 3px}"
    )
    title = html.escape(f"GAP-17 sandbox run {run_id}")
    head = f"<head><meta charset='utf-8'><title>{title}</title><style>{style}</style></head>"
    return f"<!doctype html><html>{head}<body>{''.join(body)}</body></html>\n"


def _inline(text: str) -> str:
    escaped = html.escape(text).replace("&lt;br&gt;", "<br>")
    parts = escaped.split("`")
    escaped = "".join(f"<code>{p}</code>" if i % 2 else p for i, p in enumerate(parts))
    parts = escaped.split("**")
    return "".join(f"<strong>{p}</strong>" if i % 2 else p for i, p in enumerate(parts))


def write_report(ctx: Context, results: list[TierResult]) -> Path:
    run_dir = ctx.run_dir
    data = build_results(ctx, results)
    (run_dir / "results.json").write_text(json.dumps(data, indent=2, sort_keys=True, default=str) + "\n", "utf-8")
    evidence = [
        (str(p.relative_to(run_dir)), _sha256(p))
        for p in _evidence_files(run_dir)
        if p.name not in ("report.md", "report.html")
    ]
    markdown_text = render_markdown(data, evidence)
    (run_dir / "report.md").write_text(markdown_text, "utf-8")
    (run_dir / "report.html").write_text(render_html(markdown_text, data["run_id"]), "utf-8")
    # Log before hashing: SHA256SUMS must be the last write to the run directory (logs.jsonl included).
    ctx.log.info("report.written", path=str(run_dir / "report.md"), sums=str(run_dir / _SUMS))
    sums = [f"{_sha256(p)}  {p.relative_to(run_dir)}" for p in _evidence_files(run_dir)]
    (run_dir / _SUMS).write_text("\n".join(sums) + "\n", "utf-8")
    return run_dir / "report.md"
