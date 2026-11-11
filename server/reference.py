"""Regenerate the public tool inventory from the decorated handlers."""

import ast
from pathlib import Path
from settings import ROOT
from wiki_standards import STANDARDS, standard_note


def reference():
    tree = ast.parse((ROOT / "server/production_server.py").read_text())
    tools = sorted(
        (
            node
            for node in ast.walk(tree)
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and any(ast.unparse(d).startswith("server.tool(") for d in node.decorator_list)
        ),
        key=lambda node: node.lineno,
    )
    sections = [
        "# MCP tool reference",
        "",
        f"The full connector exposes {len(tools)} tools. The selected mode determines which are registered.",
        "The live reader checks the client’s space grants. Treat access to the writer as owner-level access.",
        "Tools that call the writer require both `mnemos:read` and `mnemos:write`, including writer-backed listings.",
        "See [connection setup](operations.md#connect-an-agent) for credentials and trust boundaries.",
        "",
    ]
    for node in tools:
        name = node.name
        if name in ("search", "discover_related", "verify_wiki_publication"):
            group = {
                "search": "Export and live reader",
                "discover_related": "Additional live reader tools",
                "verify_wiki_publication": "Full connector with the writer enabled",
            }[name]
            sections.extend(["## " + group, ""])
        sections.extend(
            [
                "### `" + name + "`",
                "",
                "```python",
                f"{name}({ast.unparse(node.args)})",
                "```",
                "",
                ast.get_docstring(node) or "See the registered schema for supported arguments.",
                "",
            ]
        )
    return "\n".join(sections)


def documents():
    yield "tools.md", reference()
    for key, spec in STANDARDS.items():
        yield key + ".md", standard_note(spec)


if __name__ == "__main__":
    for name, contents in documents():
        (ROOT / "docs" / name).write_text(contents)
