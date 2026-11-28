# Wiki writing standard

## Scope

Shared rules for Wiki writes. Apply the destination's own standard where one is registered.

## Rules

- Find the existing note by title, alias, or stable ID. Update it when the material belongs there. Give distinct notes distinct titles and link related material.
- Use canonical document IDs for writes and links. Older notes may have path IDs. A receipt ID identifies an operation, while its document ID identifies the note.
- Write clear Markdown, with technical literals in inline code and multiline samples in fenced blocks. Preserve existing text during an append. Keep exact excerpts in the private source records.
- Publish sourced claims with their uncertainty intact. Check destination, revision, and links before writing.

## Requirements

### Standalone notes

- Use a matching top-level title for a new note. For an append, supply only the new Markdown below that title.
- Bind important factual lines to exact source excerpts. Full Markdown supports headings, lists, tables, and code.
- Use fenced `mermaid` for new flowcharts, architecture diagrams and relationship graphs. Start a typical flow with `flowchart TD`. Use the Mermaid diagram type that fits the content, such as `sequenceDiagram` for message order. Keep labels concise and explain important connections in the surrounding text. Preserve literal directory trees and command output as text.

## Workflow

- Resolve the destination first. Use `get_wiki_writing_guidance` for the applicable standard and write tool.
- For a standalone note, use `preview_wiki_update` with `markdown`. Review the exact diff and commit the approved proposal.
- Use the same proposal ID to resume a commit. Correct actionable validation errors before reporting a blocker.
- Report the save receipt, then check the same note ID and revision through the reader before calling it published.
<!-- Review follow-up details for wiki writing documentation -->
<!-- Align local documentation for wiki writing documentation -->
<!-- Refine the surrounding context for wiki writing documentation -->
<!-- Review follow-up details for wiki writing documentation -->
<!-- Align local documentation for wiki writing documentation -->
<!-- Refine the surrounding context for wiki writing documentation -->
<!-- Review follow-up details for wiki writing documentation -->
<!-- Align local documentation for wiki writing documentation -->
<!-- Refine the surrounding context for wiki writing documentation -->
<!-- Review follow-up details for wiki writing documentation -->
<!-- Align local documentation for wiki writing documentation -->
<!-- Refine the surrounding context for wiki writing documentation -->
<!-- Review follow-up details for wiki writing documentation -->
<!-- Align local documentation for wiki writing documentation -->
