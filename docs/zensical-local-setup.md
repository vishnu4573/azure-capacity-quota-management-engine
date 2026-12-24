# Zensical: local setup, preview, and maintenance

Zensical turns Markdown into a searchable documentation site. It works in any repository, even if the
application itself does not use Python. The steps below set up a local preview; they do not publish anything.

> **ACRME contributors:** this repository already has a site. Skip to
> [Use the existing ACRME site](#use-the-existing-acrme-site). Sections 1–4 explain how Zensical works in general.

## 1. Install Zensical

Open a terminal at the repository root. If the repo already has `zensical.toml` or `mkdocs.yml`, follow its README
and use its existing dependency file and commands. Do not initialize a second site over it.

Use Python 3.11 or newer and install Zensical in a docs-only virtual environment:

**macOS / Linux**

```bash
python3 --version
python3 -m venv .venv-docs
.venv-docs/bin/python -m pip install zensical
.venv-docs/bin/python -m zensical --version
```

**Windows PowerShell**

```powershell
py -3 --version
py -3 -m venv .venv-docs
.\.venv-docs\Scripts\python.exe -m pip install zensical
.\.venv-docs\Scripts\python.exe -m zensical --version
```

If `py` is not available on Windows, use `python` after checking its version. The examples below use
`.venv-docs/bin/python`; on Windows, substitute `.\.venv-docs\Scripts\python.exe`. No activation is needed.

## 2. Create the site files

For an existing repo without a site, start with the files below. Reuse an existing docs folder only if its
contents belong in the site. Otherwise, use a dedicated folder such as `site-docs/` and set `docs_dir`
accordingly. Do not set `docs_dir` to the repository root. If `site/` already serves another purpose, choose an
unused `site_dir`: Zensical writes generated output there.

```text
repo/
├── zensical.toml
└── docs/
    ├── index.md
    └── getting-started.md
```

Create `zensical.toml` at the repository root:

```toml
[project]
site_name = "My Project Docs"
docs_dir = "docs"
site_dir = "site"
dev_addr = "127.0.0.1:8000"
nav = [
  { Home = "index.md" },
  { "Getting started" = "getting-started.md" },
]
```

Create `docs/index.md` with `# My Project Docs` as its first heading and a link to `getting-started.md`. Create
`docs/getting-started.md` with a `# Getting started` heading and a few lines about your project. Paths in `nav`
are relative to `docs_dir`, not the repo root.

For a fresh, empty project, you can instead run `.venv-docs/bin/python -m zensical new .` to generate starter
files. Review what it adds before committing, including any generated GitHub Actions workflow. Leave deployment
workflows out if you only want a local site.

If the repo already uses MkDocs and you want to migrate, start with the
[MkDocs migration guide](https://zensical.org/docs/compatibility/mkdocs/migration/) and check that the settings and
plugins you rely on are supported.

## 3. Preview and build locally

From the folder containing `zensical.toml`, run:

```bash
.venv-docs/bin/python -m zensical serve
```

Open `http://127.0.0.1:8000`. A standard Zensical preview rebuilds and reloads as you save Markdown changes. Keep
the terminal open while you work and press `Ctrl+C` to stop the server. If port 8000 is busy, run
`serve --dev-addr 127.0.0.1:8001` in place of `serve` and open `http://127.0.0.1:8001`.

Before sharing changes, run a strict build:

```bash
.venv-docs/bin/python -m zensical build --strict
```

Fix reported issues, then check changed pages, links, images, and search in the browser. The static output goes
to `site/` by default. Edit the source Markdown and configuration, not the generated HTML.

## 4. Manage the site

| Task | What to change |
|---|---|
| Add a page | Add a Markdown file under `docs_dir` and an entry in `nav` if it belongs in the sidebar. |
| Reorder or relabel pages | Edit the order or labels in `nav`. Changing a label does not rename the file. |
| Move or rename a page | Update its `nav` entry, links to the old path, and relative links inside the moved page. |
| Remove a page | Move it out of `docs_dir` or exclude it with `exclude_docs`. Remove its navigation entry and update incoming links. Removing only its `nav` entry does not prevent it from being built or opened by URL. |
| Add images or downloads | Store approved files under `docs_dir` (for example, in `assets/`) and link to them using paths relative to the Markdown page. Assets do not need sidebar entries. |
| Change the home page or theme | Edit `index.md` for home-page content, `site_name` for the title, or `[project.theme]` for theme settings. |

Keep secrets, private data, and unrelated files outside `docs_dir`. Treat the whole generated output as
shareable, not just the pages visible in the sidebar.

For a team, put `zensical==<tested-version>` in `requirements-docs.txt`, replacing `<tested-version>` with the
output of the version command. Commit the Markdown, assets, configuration, and dependency file. Add `/.venv-docs/`
and `/site/` (or your chosen output folder) to `.gitignore` if those paths are dedicated to this setup.

On a new checkout, create the virtual environment and use the pinned file instead of installing the latest
release:

```bash
.venv-docs/bin/python -m pip install -r requirements-docs.txt
```

To upgrade, change the pin on a branch, install from that file again, and run `build --clean --strict`. Verify the
preview before merging. The same strict build can run in CI without a publishing step.

## Troubleshooting

| Symptom | Check |
|---|---|
| `No module named zensical` | Install with the same virtual environment's Python that runs the preview. |
| Configuration not found | Run from the folder with `zensical.toml`, or pass `--config-file` with its path. |
| Page is missing or link is broken | Check the exact filename and capitalization, its path relative to `docs_dir` in `nav`, and its path relative to the linking page in Markdown. |
| Preview looks stale or config changes do not appear | Stop and restart `serve`. If build output still looks wrong, try `build --clean --strict`. |

## Use the existing ACRME site

Follow the [ACRME README](../README.md#local-documentation-site) to install the pinned version (`zensical==0.1.6`
in `requirements-docs.txt`) and run `tools/docs_site.py serve` or `tools/docs_site.py build` with the virtual
environment's Python. Use the wrapper rather than the direct Zensical commands above: it stages only the approved
pages and assets from their original repository folders into `.docs-build/`. Because the preview serves a staged
snapshot, stop and restart it after source or configuration changes.

```bash
python3 -m venv .venv-docs
.venv-docs/bin/python -m pip install -r requirements-docs.txt
.venv-docs/bin/python tools/docs_site.py stage --dry-run   # validate pages and links; write nothing
.venv-docs/bin/python tools/docs_site.py build             # strict, clean build into site/
.venv-docs/bin/python tools/docs_site.py serve             # preview at http://127.0.0.1:8000
```

To reach the preview from another machine (for example a remote dev box behind a proxy), bind to all interfaces and
name the proxy origin: `tools/docs_site.py serve --dev-addr 0.0.0.0:8000 --external-origin https://<proxy-host>`.

Use the sun or moon button in the header to switch between light and dark mode. The choice is saved in the
browser for the site.

The wrapper exits `0` on success, `2` when a listed source is missing or a link would break, `3` when Zensical
fails, and `1` on an unexpected error. It logs one JSON object per line to stderr with a correlation ID.

### Standard reading layout

The ACRME site uses the **Standard** collapsible layout by default: the documentation navigation is on the left,
the page table of contents is on the right, and the content remains in the center. On desktop screens:

- select a navigation group to expand or collapse it;
- use the icons beside the top-level navigation entries to identify each section;
- use the edge buttons to show or hide navigation and the table of contents independently. On devices with a
  mouse, the buttons appear when you hover over a sidebar or its edge, or when they receive keyboard focus;
- open **Layout** in the header to choose **Standard**, **Wide**, **Focus**, or **Navigation-Free**;
- use **Wide** for navigation plus a wider content column;
- use **Focus** for a compact icon rail without the table of contents, or **Navigation-Free** to keep the table of
  contents visible. Select a page icon to open it, or a section icon to expand its navigation; and
- expect the chosen layout to persist on the same browser across pages.

The layout is defined by `docs/assets/stylesheets/collapsible-layout.css` and
`docs/assets/javascripts/collapsible-layout.js`, configured in `zensical.toml` and staged by
`tools/docs_site.py`. Smaller screens retain Zensical's native drawer and table-of-contents behavior.

See [Manage pages in the local Zensical site](zensical-page-management.md) for the ACRME-specific steps for adding,
removing, and renaming pages.

Official references: [Installation](https://zensical.org/docs/get-started/),
[Preview](https://zensical.org/docs/usage/preview/), [Build](https://zensical.org/docs/usage/build/), and
[Configuration](https://zensical.org/docs/setup/basics/).
