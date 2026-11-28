# Architecture and data ownership

A note is a Markdown file with frontmatter. Its place in the tree is a separate assignment. Moving the note can preserve its ID, history and source citations. The editor and indexer share the same rules for names, project branches and visibility.

```mermaid
flowchart TD
  B["Browser"] --> E["Editor on loopback"]
  A["Authorized agent"] --> M["MCP over HTTP"]
  M --> R["Space-filtered reader"]
  M --> W["Serialized writer"]
  W --> P["Evidence and proposals"]
  P -->|Reviewed or authorized| E
  E --> V["Vault and owner overlays"]
  V --> I["Graph, FTS5, lint and render"]
  I -->|Validated| D["Current snapshot"]
  I -->|Critical issue| X["Retain prior snapshot"]
  D --> B
  I --> R
  R --> A
```

## Trace a change

1. `server/manage.py` starts the editor, reader and writer. The editor uses the latest owner files for interactive reads. The reader uses a compiled, qualified revision.
2. `server/production_server.py` registers the tools and checks OAuth. The live reader looks up the client in `runtime/grants.json`. The writer uses a separate Unix socket and requires the additional write scope.
3. `server/write_gateway.py` accepts bounded requests, checks source evidence, stages a proposal or applies an authorized direct operation. `continuity.py` builds the cited body. `project_doc_standard.py` and `project_source.py` constrain technical coverage and provenance.
4. `owner_store.py` compares the expected revision, archives the previous content, writes a temporary file and atomically replaces the note. An owner edit on a generated page uses `generated_review.py` to preserve the base version. Changes to that base require reconciliation.
5. The launcher polls Markdown, assignments, overlays and attachment metadata every two seconds. A rebuild takes an exclusive lock. `build_graph.py` resolves links, `build_agent_index.py` computes backlinks and `build_search_index.py` indexes notes and passages. The normal build excludes raw evidence.
6. `lint_wiki.py` reports quality and privacy findings. Critical issues stop snapshot publication. `build_wiki.py` validates rendered pages and revision markers before switching the current symlink. One prior snapshot is retained.
7. `live_reader.py` checks the publication sequence, access grants, source hash and effective text. During a rebuild or a failed generation the reader can be unavailable. A saved receipt and a published revision are separate observations.

## State to protect

| Location | Purpose | Recovery implication |
| --- | --- | --- |
| `vault/owner` | Markdown and stable owner IDs | Restore with history and assignments |
| `vault/attachments` | Blobs and file metadata | Keep the pair together. Removing a referenced file can break old revisions |
| `vault/standards` | Generated writing rules | Update the source definitions and rebuild |
| `runtime/editor-organization` | Space tree, pins, aliases and placements | Losing it can change both navigation and grant scope |
| `runtime/editor-overlays` and `editor-history` | Edits on generated pages | Preserve with the underlying generated files |
| `runtime/owner-editor` | Owner history and trash | Includes recoverable deleted material |
| `runtime/continuity-private` | Evidence, citations and write state | May contain complete original turns |
| `site-data`, `vault/_meta` and `dist` | Indexes, manifests and rendered snapshots | Rebuildable, still private |

## Why these boundaries matter

A single writer avoids concurrent modifications to a proposal. A multi-note operation can record partial progress. Resume its ID before making a second request. The launcher checks the retry queue roughly every ten seconds while idle. A background rebuild or slow model can lengthen that interval.

Reader results can include text that mentions other spaces. A space grant filters accessible documents. It cannot redact names, snippets or links already written into an accessible document. Use a separately reviewed export for a narrower corpus.

The browser uses local JavaScript, a Markdown renderer and a sandboxed Mermaid frame. Unsupported rich-editor syntax opens in source mode to preserve the original. Formatting helpers only infer code references for eligible generated or provably agent-authored text. Handwritten notes retain the author's Markdown.

The deployment keeps ownership simple through one filesystem and one owner. There is no distributed locking, tenant isolation, collaborative live editing or automatic encrypted replication. Use a filesystem with reliable advisory locks, atomic replacement and symlinks.
<!-- Review follow-up details for architecture documentation -->
<!-- Align local documentation for architecture documentation -->
<!-- Refine the surrounding context for architecture documentation -->
<!-- Review follow-up details for architecture documentation -->
<!-- Align local documentation for architecture documentation -->
<!-- Refine the surrounding context for architecture documentation -->
<!-- Review follow-up details for architecture documentation -->
<!-- Align local documentation for architecture documentation -->
<!-- Refine the surrounding context for architecture documentation -->
<!-- Review follow-up details for architecture documentation -->
<!-- Align local documentation for architecture documentation -->
<!-- Refine the surrounding context for architecture documentation -->
<!-- Review follow-up details for architecture documentation -->
<!-- Align local documentation for architecture documentation -->
<!-- Refine the surrounding context for architecture documentation -->
