"""Run a bounded retry through the same serialized Wiki writer."""

import settings
import json
import socket

with socket.socket(socket.AF_UNIX) as conn:
    conn.settimeout(30)
    conn.connect(str(settings.ROOT / "runtime/write.sock"))
    conn.sendall(b'{"operation":"drain_project_ingestions","arguments":{}}\n')
    with conn.makefile("rb") as stream:
        reply = json.loads(stream.readline(1048577))
if "error" in reply:
    raise SystemExit(reply["error"])
if reply.get("state") != "idle":
    print(json.dumps(reply))
