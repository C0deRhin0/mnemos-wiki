# Workflows

## Pick the destination first

Ask `resolve_destination` about existing titles, aliases and IDs. Use `get_wiki_writing_guidance` on the chosen space. The shared rules apply everywhere. Project, daily and task workflows add constraints based on the ancestor path. Standards are generated from code.

## Record a decision and verify it

1. Fetch the current note and its `wiki_revision` if appending. For a new standalone note use `mode=create` and a matching top-level heading.
2. Supply visible source turns with unique IDs and exact quotes. Mark excerpts as partial context. A cited statement must be present in the submitted prose.
3. Call `preview_wiki_update` and show the owner the returned diff. A local draft has no proposal ID. If declined, call `cancel_wiki_update`.
4. After approval, call `commit_wiki_update` with the proposal ID. On an uncertain response inspect `get_update_status` before retrying. Call `verify_wiki_publication` with the saved document ID and revision.

For example, this is a minimal synthetic request body for the preview tool.

```json
{
  "mode": "create",
  "space_id": "personal",
  "title": "Station cadence",
  "provider": "codex",
  "session_id": "station-example",
  "turns": [{"id":"1","role":"user","text":"The station records cloud cover every five minutes."}],
  "claims": [{"turn":"1","quote":"The station records cloud cover every five minutes.","statement":"The station records cloud cover every five minutes.","status":"observed fact"}],
  "markdown": "# Station cadence\n\nThe station records cloud cover every five minutes."
}
```

## Document a project

Find the project across Idea, Ongoing and Maintaining. Check earlier names and distinguish a service inventory from a development project. Use `get_project_documentation_standard` for the current evidence contract. Preserve valuable prior material when replacing notes.

- Keep the originating problem in Documents and place the overview at the project root. Link the idea, blueprint and runbook. For a same-batch link use `[Project idea](change:idea)` with a matching change key.
- In Blueprints, trace one runtime path including a failure branch. Use a Mermaid flowchart, implementation and configuration tables, validation results and change guidance. Record the actual test revision. Mark unknowns.
- In Documents, give the operator runnable checks, expected results, failure diagnosis and a restoration procedure. Provide distinct maintainer review anchors taken from the submitted text.
- Pin a canonical HTTPS repository to its full commit ID and documentation path. For a managed service without owned code, provide the service documentation URL. For private source without a repository, review the archive with the owner first.

Use `ingest_wiki_project` for explicit ingestion or `preview_wiki_batch` for review first. On a validation error read the field, stage and note diagnostics. Repair the evidence or formatting and preserve the detailed body. Resume an accepted job using its ingestion ID. Verify each receipt independently.

## Hand off a source archive

Include shareable source, safe examples, tests, dependencies, associated documentation and a root `SOURCE_MANIFEST.md`. Remove credentials, live settings, nested archives, private data, logs and caches. Review the manifest and SHA-256 before transmitting. A project ZIP is limited to 32 MiB compressed, 128 MiB expanded and 16 MiB per member.

Request `prepare_wiki_file_upload` with the final ZIP name, exact byte size and lowercase SHA-256. Use the returned short-lived ticket within ten minutes to PUT the raw ZIP with a matching Content-Length. Get the completed receipt with `get_wiki_file_upload`. Use the returned file ID, checksum and docs path in the blueprint. A ticket ID or another storage provider's ID is insufficient.

## Resume work across clients

Use `get_context` with a short question and `detail=brief`. Page through evidence with `get_document` and check `get_sources`. Use `read_session` where the checkpoint permits it. Save a reviewed checkpoint with topic, coverage, status and next actions. `list_open_wiki_work` finds ongoing or reopened work. For offline intake, `python server/continuity.py --help` lists imports, candidate suggestions, handoff staging, evidence inspection, attachment capture and digest-bound review and publication. Only import an explicitly selected conversation.

## Build a local operations collection

Keep private imports under `runtime/imports`. Review their contents before running a generator. Generated text can include prompts, script output, system names and complete results.

| Generator | Input | Output |
| --- | --- | --- |
| `python server/generate_vault.py services` | `runtime/imports/services.yaml` following [this example](../examples/services.yaml) | Linked service inventory with operational checks |
| `python server/generate_vault.py cron` | Markdown or text job records under `runtime/imports/cron/output` or profile equivalents | Daily indexes and job, backup, brief or health records |
| `python server/generate_vault.py sessions` | Reviewed SQLite `state.db` with sessions and active messages, optionally under `profiles/<name>` | Bounded session summaries with source metadata and quality checks |

The fixture schema is in [the import test](../tests/test_storage.py). For large generated notes, inspect `server/compact_large_pages.py` on a disposable copy first. It splits generated content into linked sections. Rebuild after imports. Check the quality report before sharing. The example data does not configure a scheduler, external service or live monitoring.
<!-- Clarify implementation notes for workflows documentation -->
<!-- Capture a cleanup item for workflows documentation -->
<!-- Document the next adjustment for workflows documentation -->
<!-- Clarify implementation notes for workflows documentation -->
<!-- Capture a cleanup item for workflows documentation -->
<!-- Document the next adjustment for workflows documentation -->
<!-- Clarify implementation notes for workflows documentation -->
<!-- Capture a cleanup item for workflows documentation -->
<!-- Document the next adjustment for workflows documentation -->
<!-- Clarify implementation notes for workflows documentation -->
<!-- Capture a cleanup item for workflows documentation -->
<!-- Document the next adjustment for workflows documentation -->
<!-- Clarify implementation notes for workflows documentation -->
<!-- Capture a cleanup item for workflows documentation -->
