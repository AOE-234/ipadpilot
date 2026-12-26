# iPad Pilot — let Claude, Codex, or Gemini operate a real iPad

An MCP server plus a small on-device XCTest runner. The agent sees the screen and the
accessibility tree, and taps, swipes, drags, types, opens apps, and rearranges the Home Screen
over USB. No jailbreak and no private APIs.

```
agent CLI ──MCP/stdio──▶ mcp_server.py ──HTTP over usbmux (USB)──▶ iPadAgentRunner (XCTest, on iPad)
                              │
                              └─ oracle.py: SpringBoard layout record, app registry, devicectl screenshot
```

## One-time setup

1. iPad: Settings → Privacy & Security → **Developer Mode** on (restart and confirm).
2. Mac: Xcode → Settings → Accounts → add an Apple ID (a free one works).
   Python environment: `/opt/homebrew/bin/python3 -m venv .venv && .venv/bin/pip install -r requirements.txt`
3. Build and install the runner (your team is detected automatically):
   ```bash
   .venv/bin/python -c "import sys; sys.path.insert(0,'pilot'); import runner_ctl; print(runner_ctl.build('<UDID>'))"
   ```
4. First launch: on the iPad, Settings → General → VPN & Device Management → trust your
   Apple Development certificate. The server starts the runner on demand after that.
   Free-account signatures expire after 7 days; rebuild with step 3.

## Connect an agent

Claude Code:
```bash
claude mcp add ipadpilot -- /path/to/iPadPilot/.venv/bin/python /path/to/iPadPilot/pilot/mcp_server.py
```
Codex CLI (`~/.codex/config.toml`):
```toml
[mcp_servers.ipadpilot]
command = "/path/to/iPadPilot/.venv/bin/python"
args = ["/path/to/iPadPilot/pilot/mcp_server.py"]
tool_timeout_sec = 300
```
Gemini (Antigravity CLI bundled with Gemini.app):
```bash
/Applications/Gemini.app/Contents/Helpers/agy mcp add ipadpilot /path/to/iPadPilot/.venv/bin/python /path/to/iPadPilot/pilot/mcp_server.py
```

Environment: `IPADPILOT_UDID` (which device), `IPADPILOT_CONFIRM` = `dialog` (default: risky taps ask
you in a Mac dialog) | `deny` | `allow`, `IPADPILOT_IMG_MAX` (screenshot size).

## Tools

`screenshot` (optional numbered overlay), `list_elements`, `tap`, `long_press`, `swipe`, `drag`,
`type_text`, `press_home`, `open_app`, `list_apps`, `home_screen_layout`, `wait`.
Every action reports what it hit, how much of the screen changed, and which app is in front.

## Things measured on this iPad (iPadOS 27.2) that shaped the design

- Screenshots and SpringBoard's accessibility frames come back in portrait space while the iPad is
  in landscape. App frames and touch coordinates are in screen space. SpringBoard's root frame can
  claim landscape while its children are portrait, so the server reads the status bar's shape
  instead of trusting the root.
- The accessibility tree misses some things: system passcode/trust sheets (empty tree), and the
  Undo/Redo buttons in Home Screen edit mode. The screenshot is the fallback.
- Dropping an icon on another icon's center makes a folder. Hover in the gap between icons to
  insert instead.
- SpringBoard's layout record (`home_screen_layout`) is written lazily: about 70 s after a
  reorder. Verify after it settles, or compare with the screen.
- `setIconState` (rewriting the layout over USB) works but adds every App-Library-only app to new
  Home Screen pages. The server never calls it.
- Xcode 27's own `mcpbridge` has DeviceInteraction tools, but they reject physical iPads (simulators
  only, as of Xcode 27.2).

## Checks you can run

- `python pilot/tests/test_safety.py`: risky-label detection (catches camelCase like `DeleteButton`).
- `python pilot/checks/grounding.py`: are element boxes where the icons are? Scored against
  SpringBoard icon artwork in Apple's devicectl screenshot, with a shuffled-label control.
- `python pilot/checks/visual_layout.py`: per-slot app identity from pixels versus accessibility labels.
- `python pilot/evals/harness.py <claude|codex|gemini> <task>` / `harness.py report`: real agent
  CLIs perform tasks. Device records score them and the results go to `traces/ipadpilot.sqlite`
  with Wilson intervals.
