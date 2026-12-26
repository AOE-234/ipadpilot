"""Host-side link to the on-device runner: HTTP over a usbmux socket (USB, no Wi-Fi or port forwarder)."""
import asyncio
import json
import socket

from pymobiledevice3.usbmux import select_device

RUNNER_PORT = 8100


class RunnerError(RuntimeError):
    pass


async def _open(udid, port):
    dev = await select_device(udid)
    if dev is None:
        raise RunnerError(f"device {udid or '(any)'} not connected over USB")
    return await dev.connect(port)


def post(udid, op, timeout=120, **args):
    """Send one command. Returns parsed JSON `result`, or raw bytes for PNG responses."""
    body = json.dumps({"op": op, **args}).encode()
    try:
        sock = asyncio.run(_open(udid, RUNNER_PORT))
    except Exception as e:  # noqa: BLE001 - surface any connect failure uniformly
        raise RunnerError(f"cannot reach runner on device port {RUNNER_PORT}: {e}") from e
    sock.settimeout(timeout)
    try:
        sock.sendall(b"POST / HTTP/1.1\r\nHost: ipad\r\nContent-Type: application/json\r\n"
                     + f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)
        chunks = []
        while True:
            c = sock.recv(1 << 20)
            if not c:
                break
            chunks.append(c)
    except socket.timeout as e:
        raise RunnerError(f"runner timed out after {timeout}s on op {op}") from e
    finally:
        sock.close()
    raw = b"".join(chunks)
    head, _, payload = raw.partition(b"\r\n\r\n")
    if not head:
        raise RunnerError(f"empty response for op {op} (runner not running?)")
    ctype = next((l.split(b":", 1)[1].strip() for l in head.split(b"\r\n")
                  if l.lower().startswith(b"content-type:")), b"")
    if ctype.startswith(b"image/"):
        return payload
    msg = json.loads(payload or b"{}")
    if not msg.get("ok"):
        raise RunnerError(msg.get("error", "unknown runner error"))
    return msg["result"]
