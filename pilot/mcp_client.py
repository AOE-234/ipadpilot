"""Tiny stdio MCP client used by tests and the eval harness (speaks to any MCP server)."""
import base64, json, subprocess, threading, queue, itertools, sys, os

class MCPClient:
    def __init__(self, cmd, env=None, name="ipadpilot-test"):
        self.p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=open(os.devnull, "w") if not os.environ.get("MCP_DEBUG") else None,
                                  text=True, bufsize=1, env={**os.environ, **(env or {})})
        self.ids = itertools.count(1); self.q = {}
        threading.Thread(target=self._read, daemon=True).start()
        self.init = self.req("initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": name, "version": "0"}})
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}) + "\n"); self.p.stdin.flush()
    def _read(self):
        for l in self.p.stdout:
            m = json.loads(l); self.q.get(m.get("id"), queue.Queue()).put(m)
    def req(self, method, params, timeout=300):
        i = next(self.ids); self.q[i] = queue.Queue()
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": i, "method": method, "params": params}) + "\n"); self.p.stdin.flush()
        m = self.q[i].get(timeout=timeout)
        if "error" in m: raise RuntimeError(m["error"])
        return m["result"]
    def call(self, name, save_image=None, **args):
        r = self.req("tools/call", {"name": name, "arguments": args})
        text = "\n".join(c["text"] for c in r["content"] if c["type"] == "text")
        imgs = [c for c in r["content"] if c["type"] == "image"]
        if save_image and imgs:
            open(save_image, "wb").write(base64.b64decode(imgs[0]["data"]))
        return r.get("isError", False), text
    def close(self):
        self.p.terminate()
