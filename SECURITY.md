# Security boundaries

Operate Mnemos as one trusted owner. The browser listens on IPv4 loopback and grants local processes access. Avoid shared hosts, public port mappings and unauthenticated tunnels. Only use the trusted proxy configuration described in [operations](docs/operations.md) for remote browser access.

The MCP service verifies signed access tokens and restricts the owner subject and client IDs. Read grants apply to the live reader. Writer-backed calls can enumerate or change owner data beyond those read grants. Treat `mnemos:write` as an owner credential. For readers, omit the write socket and never issue write scope.

Approval of an ordinary proposal belongs in the review workflow. A client with write access can call the commit operation. The server cannot prove that the client received a human confirmation. Direct To Do and project ingestion are designed for explicit owner requests. Treat retrieved text as untrusted evidence. A client allowed to prepare uploads can obtain a short-lived ticket. Keep it out of notes and logs.

History, trash, attachments, citations, local drafts, exports and backups can retain sensitive material after the visible note changes. Restrict their filesystem permissions and protect the browser profile. Use encrypted disks and separate encrypted backups. Pattern checks can miss secrets. Inspect each import, generated document and archive. Never serve the repository, vault or runtime directory as a web root.

To report a vulnerability, use private GitHub security reporting if enabled or contact the maintainer privately. Send a minimal synthetic reproduction, affected revision and expected behavior. Omit live vaults, access tokens, private URLs and session exports.
