"""Run against a disposable demo. Pass --screenshots to refresh README images."""

import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:8765/"
ID = hashlib.sha256(b"mnemos-example-observatory").hexdigest()[:32]


def capture(page, name):
    if "--screenshots" in sys.argv:
        page.screenshot(path=ROOT / "docs/images" / f"{name}.png")


def run():
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        root = Path(tmp)
        for folder in ["server", "examples", "src", "ui"]:
            shutil.copytree(
                ROOT / folder,
                root / folder,
                ignore=shutil.ignore_patterns("node_modules", "__pycache__"),
            )
        subprocess.run([sys.executable, "server/manage.py", "demo"], check=True, cwd=root)
        server = subprocess.Popen([sys.executable, "server/manage.py", "serve"], cwd=root)
        try:
            for _ in range(100):
                assert server.poll() is None
                try:
                    with urllib.request.urlopen(BASE, timeout=1) as r:
                        if r.status == 200 and (root / "runtime/read.sock").exists():
                            break
                except OSError:
                    pass
                time.sleep(0.1)
            else:
                raise RuntimeError("Demo did not start")
            with sync_playwright() as pw:
                browser = pw.chromium.launch(executable_path=os.getenv("CHROMIUM"))
                page = browser.new_page(viewport={"width": 1440, "height": 1340})
                page.set_default_timeout(7000)
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.on("response", lambda r: errors.append(r.url) if r.status >= 400 else None)
                page.goto(BASE + "?id=owner%3A" + ID)
                diagram = page.locator(".wiki-diagram-image").first
                diagram.wait_for()
                assert diagram.evaluate("img => img.decode().then(()=>img.naturalWidth > 100)")
                capture(page, "guide")
                page.locator(".wiki-diagram-button").first.click()
                page.locator("dialog.wiki-diagram-dialog[open]").wait_for()
                page.keyboard.press("Escape")
                page.set_viewport_size({"width": 1440, "height": 940})
                page.goto(BASE + "?view=graph")
                page.get_by_text("View options", exact=True).click()
                page.get_by_text("MICRO", exact=True).click()
                page.get_by_text("3D", exact=True).click()
                page.wait_for_timeout(1800)
                assert "0 broken" in page.locator("body").inner_text()
                capture(page, "graph")
                page.goto(BASE + "?id=owner%3A" + ID)
                page.locator("#edit-note").click()
                page.locator("#editor").wait_for()
                capture(page, "editor")
                if not page.locator("#content").is_visible():
                    page.locator("#source-toggle").click()
                text = page.locator("#content")
                text.fill(text.input_value() + "\n\nVerified on a clear night.")
                with page.expect_response(
                    lambda r: r.request.method == "POST" and r.url.endswith("/api/notes")
                ) as change:
                    page.locator("#save").click()
                assert change.value.ok
                assert (
                    "Verified on a clear night."
                    in (root / "vault/owner" / (ID + ".md")).read_text()
                )
                page.set_viewport_size({"width": 390, "height": 844})
                page.reload()
                diagram.wait_for()
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                assert not errors, errors
                browser.close()
        finally:
            server.terminate()
            server.wait(timeout=20)


if __name__ == "__main__":
    run()
