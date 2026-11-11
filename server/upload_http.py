"""First-party raw ZIP transport. Authorization is a scoped Wiki upload ticket."""

import asyncio
import json
import re
from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse

MAX_UPLOAD = 32 * 1024 * 1024
MAX_REPLY = 65536


async def reply_from(reader):
    line = await reader.readline()
    if len(line) > MAX_REPLY or not line.endswith(b"\n"):
        raise ValueError("Incomplete writer receipt")
    return json.loads(line)


def upload_route(write_socket):
    async def receive(request):
        auth = request.headers.get("Authorization", "").split()
        if (
            len(auth) != 2
            or auth[0].lower() != "bearer"
            or not re.fullmatch(r"[A-Za-z0-9_-]{43}", auth[1])
        ):
            return JSONResponse(
                {"error": "Use the bearer token from the Wiki upload ticket."}, status_code=403
            )
        length = request.headers.get("Content-Length", "")
        if not length.isdecimal() or len(length) > 8 or not 0 < int(length) <= MAX_UPLOAD:
            return JSONResponse(
                {"error": "Send the raw ZIP with an exact Content-Length up to 32 MiB."},
                status_code=400,
            )
        if request.headers.get("Content-Type", "").split(";", 1)[0].lower() not in (
            "application/zip",
            "application/octet-stream",
        ):
            return JSONResponse(
                {"error": "Use application/zip or application/octet-stream."}, status_code=415
            )
        writer = None
        try:
            async with asyncio.timeout(90):
                reader, writer = await asyncio.open_unix_connection(str(write_socket))
                arguments = {
                    "upload_id": request.path_params["upload_id"],
                    "token": auth[1],
                    "size": int(length),
                }
                writer.write(
                    json.dumps(
                        {"operation": "receive_file_upload", "arguments": arguments}
                    ).encode()
                    + b"\n"
                )
                await writer.drain()
                reply = await reply_from(reader)
                if reply.get("state") == "ready":
                    remaining = int(length)
                    async for chunk in request.stream():
                        if len(chunk) > remaining:
                            return JSONResponse(
                                {"error": "Upload exceeds the prepared ZIP size."}, status_code=400
                            )
                        writer.write(chunk)
                        await writer.drain()
                        remaining -= len(chunk)
                    if remaining:
                        return JSONResponse(
                            {"error": "Upload ended before the prepared ZIP size."}, status_code=400
                        )
                    reply = await reply_from(reader)
                return JSONResponse(
                    reply,
                    status_code=reply.get(
                        "status", 200 if reply.get("state") == "uploaded" else 409
                    ),
                )
        except (OSError, TimeoutError, ValueError, ClientDisconnect):
            return JSONResponse(
                {"error": "Upload interrupted. Check the Wiki upload status before retrying."},
                status_code=503,
            )
        finally:
            if writer is not None:
                writer.close()

    return receive
