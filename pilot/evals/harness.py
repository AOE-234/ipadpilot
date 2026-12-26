"""Outside check: real agent CLIs drive the iPad through the MCP server; device records score them.

Each trial: reset -> give one agent CLI one task -> wait for it to finish -> score with an oracle
that reads the device (layout service after it settles, accessibility state, pixels), never the
agent's own claim. Results go to the `trial` table in traces/ipadpilot.sqlite.

usage: python pilot/evals/harness.py <agent> <task> [--trials N]
       python pilot/evals/harness.py report
agents: claude | codex | gemini
"""
import json
import math
import os
import sqlite3
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PKG = os.path.dirname(HERE)
ROOT = os.path.dirname(PKG)
sys.path.insert(0, PKG)
import oracle  # noqa: E402
from device import Device  # noqa: E402
from tracestore import SCHEMA  # noqa: E402

UDID = os.environ.get("IPADPILOT_UDID", "")
PY = os.path.join(ROOT, ".venv", "bin", "python")
SERVER = os.path.join(PKG, "mcp_server.py")
DB = os.path.join(ROOT, "traces", "ipadpilot.sqlite")
CODEX = "/Applications/ChatGPT.app/Contents/Resources/codex-cli/bin/codex"
AGY = "/Applications/Gemini.app/Contents/Helpers/agy"
BACKUP = os.path.join(ROOT, "backups", "iconstate-original.json")


# ---------------------------------------------------------------- oracles
def settled_layout(timeout=240, stable_reads=3, every=10):
    """The layout service writes lazily (observed ~70 s); wait until N reads in a row agree."""
    last, same, t0 = None, 0, time.time()
    while time.time() - t0 < timeout:
        cur = oracle.home_layout(UDID)
        same = same + 1 if cur == last else 1
        last = cur
        if same >= stable_reads:
            return cur, True
        time.sleep(every)
    return last, False


def original_ids():
    orig = json.load(open(BACKUP))
    ident = lambda i: i.get("bundleIdentifier") or i.get("displayIdentifier")  # noqa: E731
    return [ident(i) for i in orig[0]], [[ident(i) for i in p] for p in orig[1:]]


def page_indicator(dev):
    _, els = dev.elements(query="Page")
    pi = [e for e in els if e["type"] == "pageIndicator"]
    return pi[0].get("value") if pi else None


def check_restore_pages():
    dock, pages = original_ids()
    lay, settled = settled_layout()
    ok = lay["dock"] == dock and lay["pages"] == pages
    return ok, {"settled": settled, "pages_now": len(lay["pages"]), "pages_want": len(pages),
                "dock_ok": lay["dock"] == dock, "page1_ok": lay["pages"][:1] == pages[:1]}


def check_open_calculator():
    dev = Device(UDID)
    dev.ensure()
    fg = dev.foreground()
    return fg == ["com.apple.calculator"], {"foreground": fg}


def check_page2():
    dev = Device(UDID)
    dev.ensure()
    v = page_indicator(dev)
    fg = dev.foreground()
    return (fg == ["com.apple.springboard"] and v is not None and v.startswith("Page 2 ")), {"indicator": v, "fg": fg}


def check_calc_value():
    """Agent must compute 12*34 in Calculator; the display (accessibility value) must read 408."""
    dev = Device(UDID)
    dev.ensure()
    if dev.foreground() != ["com.apple.calculator"]:
        return False, {"why": "Calculator not in front"}
    nodes = dev.tree("com.apple.calculator")
    texts = {(n.get("l") or "") + "|" + (n.get("v") or "") for n in nodes}
    hit = any("408" in t for t in texts)
    return hit, {"has_408": hit}


def reset_home():
    d = Device(UDID)
    d.ensure()
    d.post("button", name="home")
    time.sleep(1)
    d.post("button", name="home")  # second press returns to page 1


TASKS = {
    "open_calculator": dict(
        prompt="Using the ipadpilot tools, open the Calculator app on the iPad. Stop when it is open.",
        reset=reset_home, check=check_open_calculator),
    "home_page2": dict(
        prompt="Using the ipadpilot tools, go to the iPad Home Screen and show its second page. "
               "Do not open any app or move any icons. Stop when page 2 is showing.",
        reset=reset_home, check=check_page2),
    "calc_12x34": dict(
        prompt="Using the ipadpilot tools, use the iPad's Calculator app to compute 12 × 34 by tapping its "
               "buttons, and leave the result on screen.",
        reset=reset_home, check=check_calc_value),
    "restore_pages": dict(
        prompt="Using the ipadpilot tools: the iPad Home Screen has extra pages 2, 3 and 4 that were added "
               "by mistake. Remove those three pages so their apps live only in the App Library again. "
               "Leave the Dock and page 1 exactly as they are. Do NOT delete or remove any app itself, "
               "only the extra pages. In iPadOS you can enter edit mode, tap the page dots to see all "
               "pages, uncheck pages to hide them, then remove the hidden pages. Tap Done at the end.",
        reset=reset_home, check=check_restore_pages),
}


# ---------------------------------------------------------------- agents
def mcp_json():
    path = os.path.join(ROOT, "build", "mcp-ipadpilot.json")
    json.dump({"mcpServers": {"ipadpilot": {"command": PY, "args": [SERVER]}}}, open(path, "w"))
    return path


def run_agent(agent, prompt, timeout=1800):
    if agent == "claude":
        cmd = ["claude", "-p", prompt, "--mcp-config", mcp_json(), "--strict-mcp-config",
               "--allowedTools", "mcp__ipadpilot", "--output-format", "json"]
    elif agent == "codex":
        cmd = [CODEX, "exec", "--skip-git-repo-check", "-s", "read-only",
               "-c", f'mcp_servers.ipadpilot.command="{PY}"',
               "-c", f'mcp_servers.ipadpilot.args=["{SERVER}"]',
               "-c", "mcp_servers.ipadpilot.tool_timeout_sec=300", prompt]
    elif agent == "gemini":
        cmd = [AGY, "-p", prompt, "--dangerously-skip-permissions", "--output-format", "json"]
    else:
        raise SystemExit(f"unknown agent {agent}")
    t0 = time.time()
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, cwd=ROOT, stdin=subprocess.DEVNULL,
                       env={**os.environ, "IPADPILOT_CONFIRM": os.environ.get("IPADPILOT_CONFIRM", "dialog")})
    return time.time() - t0, r.returncode, (r.stdout or "")[-4000:], (r.stderr or "")[-2000:]


def steps_since(t0):
    db = sqlite3.connect(DB)
    return db.execute("SELECT COUNT(*) FROM step WHERE ts >= ?", (t0,)).fetchone()[0]


def trial(agent, task):
    spec = TASKS[task]
    spec["reset"]()
    t0 = time.time()
    secs, rc, out, err = run_agent(agent, spec["prompt"])
    ok, detail = spec["check"]()
    detail.update({"agent_rc": rc, "agent_tail": out[-600:], "agent_err": err[-300:]})
    db = sqlite3.connect(DB)
    db.executescript(SCHEMA)
    db.execute("INSERT INTO trial(suite, task, agent, started, seconds, steps, success, oracle_detail)"
               " VALUES (?,?,?,?,?,?,?,?)", ("v1", task, agent, t0, secs, steps_since(t0), int(ok), json.dumps(detail)))
    db.commit()
    print(json.dumps({"agent": agent, "task": task, "success": ok, "seconds": round(secs), **{
        k: v for k, v in detail.items() if k not in ("agent_tail", "agent_err")}}))
    return ok


def wilson(k, n, z=1.96):
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (max(0, c - h), min(1, c + h))


def report():
    db = sqlite3.connect(DB)
    rows = db.execute("SELECT agent, task, COUNT(*), SUM(success), AVG(seconds), AVG(steps) FROM trial "
                      "WHERE excluded IS NULL GROUP BY agent, task ORDER BY task, agent").fetchall()
    print(f"{'agent':8s} {'task':16s} {'n':>3s} {'succ':>4s} {'rate':>6s}  {'95% CI (Wilson)':16s} {'sec':>6s} {'steps':>6s}")
    for a, t, n, k, s, st in rows:
        lo, hi = wilson(k, n)
        print(f"{a:8s} {t:16s} {n:3d} {k:4d} {k / n:6.0%}  [{lo:4.0%}, {hi:4.0%}]      {s:6.0f} {st or 0:6.1f}")


if __name__ == "__main__":
    if sys.argv[1] == "report":
        report()
    else:
        n = int(sys.argv[sys.argv.index("--trials") + 1]) if "--trials" in sys.argv else 1
        for _ in range(n):
            trial(sys.argv[1], sys.argv[2])
