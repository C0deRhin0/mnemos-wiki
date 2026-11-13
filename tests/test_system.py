"""Exercise the actual publisher, loopback OAuth, MCP client, sockets and storage."""

import asyncio
import io
import zipfile
import hashlib
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time

import httpx2
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

ROOT = Path(__file__).resolve().parents[1]


def test_end_to_end():
    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        root = Path(directory)
        for name in ["server", "examples", "src"]:
            shutil.copytree(ROOT / name, root / name)
        python = sys.executable
        subprocess.run([python, "server/manage.py", "demo"], cwd=root, check=True)
        runtime = root / "runtime"
        shutil.copyfile(root / "examples/grants.json", runtime / "grants.json")
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
        jwk.update(kid="ephemeral", use="sig", alg="RS256")

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                self.wfile.write(json.dumps({"keys": [jwk]}).encode())

        with HTTPServer(("127.0.0.1", 0), Handler) as issuer:
            threading.Thread(target=issuer.serve_forever, daemon=True).start()
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            auth = f"http://127.0.0.1:{issuer.server_port}"
            resource = f"http://127.0.0.1:{port}/mcp"
            config = dict(
                issuer=auth,
                jwks_url=auth + "/keys",
                resource=resource,
                owner_subject="example",
                client_ids=["example-client"],
            )
            (runtime / "owner.json").write_text(json.dumps(config))

            def token(scope):
                return jwt.encode(
                    dict(
                        iss=auth,
                        aud=resource,
                        sub="example",
                        iat=int(time.time()),
                        exp=int(time.time()) + 120,
                        typ="Bearer",
                        scope=scope,
                        azp="example-client",
                    ),
                    key,
                    algorithm="RS256",
                    headers={"kid": "ephemeral"},
                )

            processes = []
            try:
                for script, args in [
                    ("write_gateway", ["."]),
                    (
                        "live_reader",
                        [
                            "--root",
                            root,
                            "--policy",
                            runtime / "grants.json",
                            "--socket",
                            runtime / "read.sock",
                        ],
                    ),
                    (
                        "production_server",
                        [
                            "--port",
                            str(port),
                            "--owner-config",
                            runtime / "owner.json",
                            "--live-socket",
                            runtime / "read.sock",
                            "--write-socket",
                            runtime / "write.sock",
                        ],
                    ),
                ]:
                    processes.append(
                        subprocess.Popen([python, "server/" + script + ".py", *args], cwd=root)
                    )
                for _ in range(150):
                    assert all(proc.poll() is None for proc in processes)
                    try:
                        with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                            break
                    except OSError:
                        time.sleep(0.1)
                assert httpx2.post(resource, json={}).status_code == 401
                asyncio.run(exercise(resource, token("mnemos:read"), root, False))
                asyncio.run(exercise(resource, token("mnemos:read mnemos:write"), root, True))
            finally:
                for proc in processes:
                    proc.terminate()
                for proc in processes:
                    proc.wait(timeout=10)
                issuer.shutdown()


async def exercise(url, token, root, writable):
    async with httpx2.AsyncClient(headers={"Authorization": "Bearer " + token}) as http:
        async with streamable_http_client(url, http_client=http) as (read, write, *_):
            async with ClientSession(read, write) as client:
                await client.initialize()
                tools = (await client.list_tools()).tools
                print("Tools", len(tools))
                assert len(tools) == 34

                async def call(tool, **params):
                    result = await client.call_tool(tool, params)
                    assert not result.is_error, result.content
                    return result.structured_content or json.loads(result.content[0].text)

                assert "Observatory field guide" in str(
                    await call("search_wiki", query="Observatory")
                )
                assert all(
                    hit["title"] != "Field station charter"
                    for hit in (await call("search_wiki", query="charter"))["results"]
                )
                todo = dict(title="Check the sky", description="Record cloud cover before sunset.")
                if not writable:
                    assert (await client.call_tool("add_wiki_todo", todo)).is_error
                    return
                task = await call("add_wiki_todo", **todo)
                assert task["state"] == "saved"
                assert (await call("add_wiki_todo", **todo))["duplicate"]
                assert "Check the sky" in str(await call("list_wiki_todos"))
                await call("create_wiki_project", name="Night watch")
                assert "Night watch" in str(await call("list_wiki_projects"))
                payload = io.BytesIO()
                with zipfile.ZipFile(payload, "w") as bundle:
                    bundle.writestr("SOURCE_MANIFEST.md", "Only synthetic source and docs.")
                    bundle.writestr("docs/design.md", "# Night watch")
                    bundle.writestr("station.py", 'print("clear")')
                content = payload.getvalue()
                checksum = hashlib.sha256(content).hexdigest()
                ticket = await call(
                    "prepare_wiki_file_upload",
                    name="station.zip",
                    size=len(content),
                    sha256=checksum,
                )
                assert ticket["state"] == "ready"
                response = await http.put(
                    ticket["upload_url"],
                    headers={
                        "Authorization": "Bearer " + ticket["upload_token"],
                        "Content-Type": "application/zip",
                    },
                    content=content,
                )
                assert response.is_success, response.status_code
                receipt = await call("get_wiki_file_upload", upload_id=ticket["upload_id"])
                assert (
                    receipt["sha256"] == checksum
                    and receipt["file_id"] == response.json()["file_id"]
                )
                statement = "The station records cloud cover every five minutes."
                spec = dict(
                    mode="create",
                    space_id="personal",
                    title="Station cadence",
                    provider="codex",
                    session_id="fixture",
                    turns=[dict(id="1", role="user", text=statement)],
                    claims=[
                        dict(turn="1", quote=statement, statement=statement, status="observed fact")
                    ],
                    markdown="# Station cadence\n\n" + statement,
                )
                pending = await call("preview_wiki_update", **spec)
                assert not any(
                    "Station cadence" in p.read_text() for p in (root / "vault/owner").glob("*.md")
                )
                ref = dict(proposal_id=pending["proposal_id"])
                saved = await call("commit_wiki_update", **ref)
                assert saved["state"] == "committed"
                assert saved == await call("commit_wiki_update", **ref)
                subprocess.run([sys.executable, "server/manage.py", "build"], cwd=root, check=True)
                assert "Station cadence" in str(await call("search_wiki", query="cadence"))
