# Operations guide

## Start and stop

Use Python 3.13 on macOS or Linux. Activate the virtual environment from the [quick start](../README.md#quick-start) and run all commands from the checkout root. Use a short checkout path because Unix socket addresses have platform-specific length limits. Avoid network filesystems.

| Command | Effect |
| --- | --- |
| `python server/manage.py build` | Initialize private directories, regenerate standards, rebuild the graph and index, lint and publish a validated snapshot |
| `python server/manage.py demo` | Seed an empty owner collection with eight fictional notes and build it |
| `python server/manage.py serve` | Build, start the browser and socket workers, watch for changes, and retry queued project writes |
| `python server/wiki_query.py observatory --no-raw` | Query the local compiled index outside the browser |
| `python server/lint_wiki.py --fail-on high` | Inspect broken links, missing metadata and quality issues |
| `python server/audit_wiki.py --write-report` | Produce a local document quality inventory |

Stop the launcher with Ctrl+C before maintenance. Stop the separate MCP HTTP server as well. Reopen with `serve`. A second launcher cannot acquire the instance lock. A saved change can appear in the editor while the previous reader version remains live.

## Browser access

Default `http://127.0.0.1:8765` grants access to the local user and other local processes. Keep the port private. For a trusted Tailscale deployment, set `MNEMOS_ORIGIN` to the exact HTTPS origin without a path and `MNEMOS_OWNER_ID` to the numeric identity. Start the launcher under a dedicated OS account. Use the same origin for the connector process.

The trusted reverse proxy must preserve the configured Host, remove any incoming `X-Mnemos-Client` and set a single replacement containing the verified tailnet peer IP. The server runs `/usr/bin/tailscale whois --json` and checks IP, owner and node tags. Only use a proxy on a trusted host with no untrusted local clients. Test denial from a different user and with a missing header. A domain name alone provides no authentication.

## Connect an agent

1. Supply an OAuth issuer and register the client. The connector validates tokens and exposes a protected resource. It does not provide an identity provider or register clients.
2. Copy [owner.json](../examples/owner.json) to `runtime/owner.json` and replace every placeholder. Use HTTPS. The issuer and JWKS authority must match. The resource path is `/mcp`. Set your owner subject and permitted client IDs. Restrict this file to the service account.
3. Edit `runtime/grants.json` using [grants.json](../examples/grants.json) as a template. The default grants nobody access. Each live reader client needs an array of permitted space IDs. A parent includes descendants. `*` grants every space.
4. Start `serve`. In a second activated terminal run the following for read-only live access.

```sh
python server/production_server.py --owner-config runtime/owner.json \
  --live-socket runtime/read.sock --port 8080
```

Point a Streamable HTTP client at the configured resource through a trusted HTTPS proxy that preserves Host. A signed RS256 token needs a key ID, matching issuer, audience, owner subject, timestamps, allowed `azp`, `typ` of `Bearer` and space-separated `scope` including `mnemos:read`. The connector binds to loopback by default. Ensure the required protected-resource metadata routes are reachable. Never forward the editor as an unauthenticated public site.

For **owner-level writes**, add `--write-socket runtime/write.sock` and issue both `mnemos:read` and `mnemos:write`. Limit those credentials to a trusted agent. The same service accepts the scoped upload ticket at `/wiki-files/upload/{upload_id}`. Avoid logging authorization headers. Test with a disposable vault before enabling real clients.

For a **frozen read-only collection**, audit the current index and produce an export in a new directory. Inspect the manifest and every selected note before giving access. Every authorized export client can see that set.

```sh
python server/audit_wiki.py --write-report
python server/build_export.py site-data runtime/reviewed-export
python server/production_server.py --owner-config runtime/owner.json \
  --export runtime/reviewed-export --port 8080
```

## Optional local retrieval

SQLite FTS5 is sufficient for the normal build. For semantic ranking install `fastembed`, `onnxruntime` and `tokenizers`, provision compatible BGE small English v1.5 assets under `runtime/models/bge-small-en-v1.5` and set `MNEMOS_EMBEDDINGS=1`. The reader expects `tokenizer.json` and `model_optimized.onnx`. The index provider may try a network model download when the local directory is absent. Verify provenance, licensing and offline operation before use. The semantic reader can fall back to lexical results. An index build that fails to load the provider needs the assets fixed or embeddings disabled.

## Backup and recovery

Run as the owner with a private destination outside the checkout. The snapshot contains plaintext notes, historical material, code, attachments, evidence and indexes. Restrict access and encrypt it separately. Keep identity configuration, grants, import sources, model assets and environment settings in their own protected backup.

```sh
python server/backup.py snapshot . ../mnemos-snapshot.tar.gz
python server/backup.py unpack ../mnemos-snapshot.tar.gz ../mnemos-restore
cd ../mnemos-restore
python server/manage.py build
```

Use a new archive name and a nonexistent restore directory. The snapshot copies SQLite databases through their backup APIs. Unpack checks the file manifest and SQLite integrity. Keep an independent trusted digest to detect tampering. Recreate the virtual environment if necessary. Restore grants only after verifying the notes, history, attachments and search in isolation. Preserve the original installation until a representative write and reader verification both pass. A rollback to an older snapshot can lose intervening writes.

## Diagnose by symptom

| Symptom | Inspect | Next action |
| --- | --- | --- |
| Editor loads, reader is stale | Check the saved revision, `dist/current/publication.json` and lint report | Wait for the active rebuild. Fix the reported issue and rebuild if publication failed |
| MCP is unauthorized | Check resource URL, issuer, clock, key ID, client ID and scopes | Correct identity configuration without printing the token. Restart the connector |
| Search has no hits | Compare local query with the client's grants and the document's publication status | Correct the scope or index. Do not broaden grants as a diagnostic shortcut |
| Write timed out | Inspect proposal status or resume the same ingestion ID | Reuse saved progress before issuing another request |
| Diagram shows code | Check the language tag, allowed syntax and same-origin frame assets | Validate Mermaid locally. Keep the frame sandbox intact |
| Port in use or socket error | Check the owning process, directory permissions and absolute socket path length | Stop only your previous instance or use a shorter checkout path |
<!-- Align local documentation for operations documentation -->
<!-- Refine the surrounding context for operations documentation -->
<!-- Review follow-up details for operations documentation -->
<!-- Align local documentation for operations documentation -->
<!-- Refine the surrounding context for operations documentation -->
<!-- Review follow-up details for operations documentation -->
<!-- Align local documentation for operations documentation -->
<!-- Refine the surrounding context for operations documentation -->
<!-- Review follow-up details for operations documentation -->
<!-- Align local documentation for operations documentation -->
<!-- Refine the surrounding context for operations documentation -->
<!-- Review follow-up details for operations documentation -->
<!-- Align local documentation for operations documentation -->
<!-- Refine the surrounding context for operations documentation -->
<!-- Review follow-up details for operations documentation -->
