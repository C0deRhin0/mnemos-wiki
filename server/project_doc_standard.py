"""Shared project authoring contract for MCP discovery and write validation."""

PROJECT_MAX_CLAIMS = 64
EVIDENCE_STATUSES = (
    "decision",
    "observed fact",
    "preference",
    "hypothesis",
    "open question",
    "next action",
)
EVIDENCE_CLAIM_CONTRACT = {
    "required": {
        "turn": "The exact id of a source in the submitted turns list.",
        "quote": "An exact excerpt from that turn's text.",
        "statement": "One complete line from the note's Markdown, including any formatting.",
        "status": "One of the values in allowed_statuses.",
    },
    "optional_source_fields": {
        "source_file": "The source's file path.",
        "source_locator": "A line number, heading, symbol or test name. Include source_file with it.",
    },
    "allowed_statuses": EVIDENCE_STATUSES,
    "example": {
        "turn": "acceptance-1",
        "quote": "The local health check passed.",
        "statement": "- The local health check passed.",
        "status": "observed fact",
        "source_file": "docs/validation.md",
        "source_locator": "Local checks",
    },
}

# Section IDs stay stable. These structures are checked on new or revised technical notes.
REQUIRED_TABLES = {
    "blueprint": {
        "implementation": ("Behavior", "Implementation", "Verification"),
        "configuration": ("Setting", "Default or current value", "Override or verification"),
        "validation": ("Check", "Expected", "Observed or evidence gap"),
    },
    "runbook": {
        "checks": ("Check", "Command or action", "Expected result"),
        "troubleshooting": ("Symptom", "Diagnostic action", "Next step"),
    },
}
FLOW_DIAGRAM = {
    "role": "blueprint",
    "sections": ("design", "runtime"),
    "formats": ("mermaid",),
    "guidance": (
        "Show the main path from entry point to result with named components and directional arrows. "
        "Include material dependencies, state stores or external boundaries, and important failure branches where supported. "
        "Use a fenced mermaid flowchart. Start with flowchart TD for a top-to-bottom layout unless another direction reads better. "
        "Use named nodes and concise labels. A simple system may use a short flow. "
        "Leave custom styling, clickable nodes and configuration directives out. "
        "Explain what the arrows represent and describe failure behavior in the prose. "
        "If the flow cannot be established from available sources, record a specific 'Evidence gap: Flow diagram — …' line in Runtime."
    ),
}

HANDOFF_WORKFLOW = (
    "Use Markdown tables with the standard's headings and at least one complete row. Include actual files, "
    "symbols, commands, settings or observed results when known. Record a specific evidence gap in the relevant "
    "cell when they are unknown. Place source-backed lines or source references next to consequential details. "
    "Preserve detailed existing material and adapt its structure where necessary. Use tables and diagrams to aid navigation, "
    "and keep the supporting reasoning, walkthrough and failure paths in prose. "
    "Keep credentials and private payloads out of examples. Label synthetic examples and historical results. "
    "A small project may use compact sections when they still let a maintainer trace behavior and verify a change."
)

STANDARD = {
    "idea": {
        "problem": "Describe the original problem, who or what it affected, and the starting point or manual workaround. Preserve the original rationale and distinguish later decisions.",
        "outcome": "State the intended outcome, how success would be observed, and the alternatives or trade-offs originally considered when recorded.",
        "scope": "Record initial scope, explicit exclusions, early constraints and any missing historical evidence.",
    },
    "overview": {
        "status": "Summarize purpose, current lifecycle with reasons, usable entry points, shipped capabilities, unresolved limitations and the next material work. Distinguish confirmed results from plans.",
        "navigation": "Link to the Project idea, Blueprint and Runbook when available. Use a canonical Wiki note ID or the reader URL. Explain what each is for and where a new maintainer should start.",
    },
    "blueprint": {
        "design": "Name the deployed components, ownership, responsibilities and connections. Explain the important design decisions and their trade-offs. Distinguish optional components from the default path.",
        "runtime": "Trace a representative request or operation from input to output. Cover validation, state changes or storage, major branches, failure reporting and retry behavior where applicable.",
        "implementation": "Use the implementation table to map behavior to files and symbols or managed settings, and the tests or checks that protect it. Explain which entry point a maintainer should inspect first and what changes together.",
        "configuration": "Use the configuration table for settings and effective defaults, overrides and verification. Explain precedence and whether changes need a reload or restart. Name persistent state and secret references where they matter.",
        "operating_constraints": "Document supported environments, resource and concurrency limits, known failure conditions and the degraded or stopped behavior. Give actual known limits where available and explain what an operator should check when approaching them.",
        "boundaries": "Describe important contracts with concrete inputs, outputs and error behavior. Name required dependencies, permissions, data storage and trust boundaries. Identify operations with material side effects.",
        "validation": "Use the validation table for checks, expected behavior and observed results or gaps. Record tested revision or date, environment, scope and limits. Distinguish live verification, automated fixtures and historical reports.",
        "changes": "Explain the impact and sequence of changing key components or settings. Record pre-change artifacts and checks, acceptance criteria, irreversible or incompatible changes, rollback boundaries and recovery verification.",
    },
    "runbook": {
        "prerequisites": "Identify the responsible owner or role, supported environments, access and setup prerequisites, required dependencies, and where commands or actions run.",
        "checks": "Use the operator checks table for routine and post-change verification. Give runnable commands or exact actions, working context, expected results and what to do when results differ.",
        "troubleshooting": "Use the troubleshooting table to connect recognizable symptoms to diagnostics and the safest next step. Explain how to interpret observations and when to escalate.",
        "recovery": "Explain what to preserve before rollback, what to restore, how to restore it, what data could be affected, and how to confirm recovery. State when to stop and escalate, and whether the recovery path has been exercised.",
    },
}

EVIDENCE_SECTIONS = {
    "blueprint": (
        "design",
        "runtime",
        "implementation",
        "configuration",
        "operating_constraints",
        "validation",
    ),
    "runbook": ("checks", "recovery"),
}

MAINTAINER_REVIEW = {
    "blueprint": {
        "runtime": "Trace a representative request or operation through the implementation, including what happens when it fails.",
        "implementation": "Point to the implementation and the check that protects it.",
        "configuration": "Identify a meaningful setting or default and where it is configured or checked.",
        "validation": "Name a check, what was observed, and its scope or evidence gap.",
        "changes": "Explain how to verify a change or recognize successful recovery.",
    },
    "runbook": {
        "checks": "Give an actionable check and its expected result.",
        "troubleshooting": "Connect a symptom to a diagnostic action and the next decision.",
        "recovery": "Give the recovery action and how to confirm it worked, or identify the specific missing recovery evidence.",
    },
}

MAINTAINER_WORKFLOW = (
    "After drafting a Blueprint or Runbook, read it as an incoming maintainer. For each required maintainer_review key, "
    "submit one distinct exact line from the corresponding mapped section. Choose a line that answers the check, "
    "and cite it with source_file and source_locator, or use a specific Evidence gap: line if the evidence is unavailable. "
    "Revise sparse sections before submitting. Mnemos checks the anchors and evidence. The author must judge whether "
    "the instructions are usable and the evidence supports the stated conclusions. "
    "After saving, use the reader verification result for the exact saved revisions and expected spaces. "
    "If the reader is refreshing, resume the same ingestion or verify the same receipt. "
    "Do not describe an awaiting or superseded revision as published."
)

AUTHORING = (
    "Review the relevant implementation, configuration, tests and operating docs available to you. "
    "Draft a complete Markdown note even when the owner's request is brief. "
    "Use inline backticks for literal commands, file paths, setting names and identifiers. "
    "Use fenced Markdown blocks with an appropriate language label for multi-line code, configuration or terminal output. "
    "Preserve exact literals and keep explanatory prose outside code blocks. "
    "Give the next maintainer enough to trace behavior, find where to change it and verify the result. "
    "Use the source files themselves to write the handoff. In blueprints, tie the request flow to code "
    "or configuration and pair the implementation with matching tests and observed results. In runbooks, "
    "give repeatable steps with the working directory or console, exact command or action, expected output, "
    "failure diagnosis and a recovery check. Record inaccessible or unverified evidence explicitly. "
    "Every project note needs 1 to 64 claims. Each claim has turn (the submitted source ID), quote (exact source excerpt), "
    "statement (the complete Markdown line), and status (such as observed fact). Use source_file and source_locator "
    "for file citations. Do not use turn_id or line as field names. The Wiki assigns the source version. "
    "Supply section_map mapping the required keys for the document role to unique Markdown headings. "
    "For evidence-required sections, cite an exact draft line or add an Evidence gap: line with the specific missing evidence. "
    "In repository-backed blueprints, each evidence-required section needs its own cited file and "
    "locator (line, symbol, heading or test name), or a specific Evidence gap. The repository link alone is insufficient. "
    "Before revising a blueprint, compare it against the current note and preserve verified specifics, including component relationships, actual settings and defaults, measured limits, constraints and failure behavior. "
    "When evidence supersedes an old detail, show what changed and why. Use the reviewed replacement workflow for intentional deletions. "
    "An explicit ingestion request remains active after the owner answers a blocking question or approves a specific upload. "
    "Use the available sources to assemble the evidence, validate and save the requested notes, and verify the receipt before ending the turn. "
    "An uploaded archive, draft or pending receipt is an intermediate result. Resolve routine validation errors yourself and check queued saves to completion. "
    "Ask the owner only for a decision, permission or essential evidence you cannot obtain. For unavailable nonessential evidence, record a specific gap and continue. "
    "Use revision receipts to report the actual saved destinations, section coverage and material gaps for direct ingestion. Show an exact diff if the owner requested a preview."
)

SOURCE_HANDOFF = (
    "For a software blueprint confirm the canonical repository with the owner if it is unknown. "
    "Use project_source kind repository with HTTPS url, full commit and docs_path. "
    "When there is no repository, prepare a complete ZIP of the shareable source, tests, "
    "build and dependency manifests, example configuration and associated docs. Put the manifest of "
    "included and intentionally excluded paths at exactly SOURCE_MANIFEST.md in the ZIP root, "
    "outside any enclosing project directory. Before requesting upload approval, open the final ZIP, "
    "verify that exact root member and the actual docs_path, and compute SHA-256 for those final bytes. "
    "Exclude secrets, real deployment configuration, "
    "private keys and certificates, logs, private data, caches and environments. Show the manifest "
    "and get permission before uploading sensitive or work-owned material. Use prepare_wiki_file_upload "
    "and send the final local ZIP directly to the returned Wiki URL. Retrieve the Wiki Files receipt "
    "with get_wiki_file_upload if the response is interrupted. Wiki Library Files also uploads to the same store. "
    "Use the native Wiki Files receipt, then pass project_source kind archive with its file_id, sha256 and docs_path. "
    "docs_path is relative to the revision or archive root. Show the source link and version in the preview or save receipt. "
    "Use kind managed_service with an HTTPS documentation url only where the integration has no project-owned source code."
)
