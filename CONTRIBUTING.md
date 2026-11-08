# Contributing

Use a clean clone and synthetic data. Keep the data directories out of Git. Reproduce a problem with the smallest note, source turn or archive possible.

```sh
python3.13 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-dev.txt
python -m pytest -q
ruff check server tests --select F821,F822,F823
python -m playwright install chromium
python tests/browser.py
```

The integration suite starts a local test issuer with an ephemeral RSA key, connects a real MCP client and exercises the reader and writer with disposable storage. The browser test needs port 8765 free. It exercises a rendered Mermaid diagram, full view, graph controls, a saved Markdown revision and a phone-sized viewport. Pass `--screenshots` to refresh the README images from the isolated demo only.

Use `python server/reference.py` after changing the tool surface or standards. Review the resulting Markdown. For the editor bundles, see the [locked build instructions](ui/build/README.md). Keep dependency notices current. Never submit live content, generated indexes, private credentials or browser storage in a report.
