# Mnemos Wiki

**A self-hosted Markdown workspace for people and AI agents.**

Write a decision once. Find its sources six months later. Hand the next session a few relevant passages, then review what the agent wants to change.

[Quick start](#quick-start) · [34 MCP tools](docs/tools.md) · [Architecture](docs/architecture.md) · [Operations](docs/operations.md) · [Security](SECURITY.md)

![Observatory field guide with a rendered Mermaid decision tree and navigation by space](docs/images/guide.png)

## Quick start

Use a trusted, single-user macOS or Linux machine with Python 3.13, SQLite FTS5 and a short local checkout path. The browser assets are included. You can explore the library without an AI account, model download, database server or Node installation.

```sh
python3.13 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
python server/manage.py demo
python server/manage.py serve
```

Open [the library](http://127.0.0.1:8765/) and search for **Observatory field guide**. Try **View full size**, open the source, and follow a link from **Nightly log**. The eight fictional notes and four generated standards are all local. Stop the server with Ctrl+C. Use `serve` alone for a fresh collection without example notes or to reopen an existing one.

**Local access is owner access.** The default listener trusts local processes. Keep it on loopback. Read the [deployment guide](docs/operations.md) before enabling a proxy or an agent.

## What you can do

| When you need to… | Use |
| --- | --- |
| Write and revise | Visual editing, Markdown source mode, tables, task lists, code, internal links, Mermaid, preview, local drafts and revision conflict checks |
| Organize a collection | Nested spaces, categories, descriptions, pins, renames, moves, project lifecycle, recent notes, trash and restore |
| Find the evidence | Keyword and passage search, optional local embeddings, backlinks, related notes, source turns and revision-bound context packets |
| Explore relationships | Macro and micro graphs, 2D or 3D, zoom-dependent titles, focus, draggable nodes, type and space filters |
| Hand work to another session | Portable conversation evidence, session checkpoints, unresolved questions, file references and follow-up actions |
| Govern AI writing | Destination discovery, standards, cited claims, reviewable diffs, owner-directed capture, idempotent receipts and reader verification |
| Keep operations visible | Service inventories, scheduled job archives, daily activity, quality reports, private snapshots and restore rehearsal |

![Graph view of fictional stations, notes and standard spaces, with display controls](docs/images/graph.png)

## Give an agent the right amount of access

Start with the [OAuth setup](docs/operations.md#connect-an-agent). A frozen export exposes five tools. A live reader exposes eleven. Enabling the writer brings the total to 34. The [tool reference](docs/tools.md) includes their arguments and behavior.

| Intent | What happens |
| --- | --- |
| “Find last night’s observations and cite the source.” | The reader returns accessible matches, passages, revisions and source links. |
| “Draft a note about station calibration.” | The agent stages an exact diff. Review it before committing. |
| “Add a task to check the weather sensor.” | An explicit capture request authorizes one To Do. An identical capture reuses its existing ID. |
| “Ingest the observatory project.” | The project workflow validates linked notes, technical evidence and source handoff before saving. Ask for a preview to review first. |
| “Continue this investigation tomorrow.” | A checkpoint preserves coverage, open questions, source references and the latest reviewed state. |

The owner controls which client can write. A tool call cannot establish what a human intended. See [approval boundaries](SECURITY.md) before delegating access.

![The field guide in Markdown source mode with its diagram and measurement table](docs/images/editor.png)

## Read the standards

The application generates its Standards notes from the same definitions used to guide MCP clients. Read the [shared rules](docs/wiki-writing.md), [project requirements](docs/projects.md), [daily activity format](docs/daily-activity.md) and [To Do rules](docs/todo.md). For a practical walkthrough, see [agent workflows](docs/workflows.md).

## Development status

This is a single-owner release. The local workflow, isolated OAuth integration and recovery tests use synthetic data. Real identity providers, remote deployment, large collections and optional model performance require evaluation in your environment. Review the [test instructions](CONTRIBUTING.md) and [storage model](docs/architecture.md) before adapting it.

Released under the [MIT license](LICENSE). The [editor dependencies](ui/licenses/README.md) and [Mermaid](src/assets/vendor/mermaid-11.17.2.LICENSE) retain their own licenses.
