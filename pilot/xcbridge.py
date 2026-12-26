"""Minimal persistent MCP client for Xcode's `xcrun mcpbridge` (stdio JSON-RPC)."""
import itertools
import json
import queue
import subprocess
import threading


class XcodeBridge:
    def __init__(self, cmd=("xcrun", "mcpbridge")):
        self.p = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
        )
        self.ids = itertools.count(1)
        self.pending = {}
        self.lock = threading.Lock()
        threading.Thread(target=self._reader, daemon=True).start()
        threading.Thread(target=self._drain_stderr, daemon=True).start()
        self.server_info = self.request(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "ipadpilot", "version": "0.1"},
            },
            timeout=120,
        )
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def _drain_stderr(self):
        stderr = self.p.stderr
        if stderr is None:
            return
        for _ in stderr:
            pass

    def _reader(self):
        stdout = self.p.stdout
        if stdout is None:
            return
        for line in stdout:
            try:
                m = json.loads(line)
            except ValueError:
                continue
            q = self.pending.get(m.get("id"))
            if q:
                q.put(m)

    def _send(self, m):
        stdin = self.p.stdin
        if stdin is None:
            raise RuntimeError("mcpbridge stdin pipe is unavailable")
        with self.lock:
            stdin.write(json.dumps(m) + "\n")
            stdin.flush()

    def request(self, method, params, timeout=300):
        i = next(self.ids)
        q = queue.Queue()
        self.pending[i] = q
        self._send({"jsonrpc": "2.0", "id": i, "method": method, "params": params})
        try:
            m = q.get(timeout=timeout)
        finally:
            self.pending.pop(i, None)
        if "error" in m:
            raise RuntimeError(f"{method}: {m['error']}")
        return m["result"]

    def call(self, tool, timeout=300, **args):
        r = self.request("tools/call", {"name": tool, "arguments": args}, timeout=timeout)
        sc = r.get("structuredContent")
        if r.get("isError"):
            raise RuntimeError(
                f"{tool} failed: "
                + " ".join(c.get("text", "") for c in r.get("content", []))
            )
        if sc is None:
            txt = " ".join(
                c.get("text", "") for c in r.get("content", []) if c.get("type") == "text"
            )
            try:
                sc = json.loads(txt)
            except ValueError:
                sc = {"text": txt}
        return sc

    def close(self):
        try:
            self.p.terminate()
        except OSError:
            pass
