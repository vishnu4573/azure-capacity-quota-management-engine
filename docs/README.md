# Repository documentation index (contributors)

This page is for contributors browsing the repository. It is not part of the generated site; the site home page is
[`index.md`](index.md).

| Folder / file | Contents | In the site |
|---------------|----------|-------------|
| [`architecture/`](architecture/) | Azure CRG Phase 2 target-state architecture (Markdown source + PDF) | Yes |
| [`analysis/`](analysis/) | Focused compatibility and option analyses that do not replace the approved architecture | Yes |
| [`design/`](design/) | GAP-17 engineering design (Draft v0.4, Markdown + PDF), End-User Guide, Maintainer's Guide | Yes |
| [`research/`](research/) | Capacity reservation research and costing supplement (Markdown + PDF) | Yes |
| [`diagrams/`](diagrams/) | draw.io diagrams plus a Mermaid source for every view; [`diagrams/index.md`](diagrams/index.md) renders the Mermaid set | Yes (renders Mermaid; downloads draw.io) |
| [`binding-rules-audit.md`](binding-rules-audit.md) | Audit of the repository against the twelve ACRME binding rules | Yes |
| [`zensical-local-setup.md`](zensical-local-setup.md) | Installing Zensical and previewing the site | Yes |
| [`zensical-page-management.md`](zensical-page-management.md) | Adding, removing and renaming site pages | No |
| `README.md` (this file) | Contributor index | No |

Markdown is the source of truth. PDFs are exports; regenerate them with the `pandoc` command in the
[root README](../README.md#regenerating-the-pdfs) after editing a document.
