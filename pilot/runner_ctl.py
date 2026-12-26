"""Build, start, and health-check the on-device XCTest runner."""
import glob
import os
import plistlib
import re
import subprocess
import time

from transport import RunnerError, post

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.join(HERE, "runner", "iPadAgentRunner.xcodeproj")
DERIVED = os.path.join(HERE, "..", "build", "dd")
LOG = os.path.join(HERE, "..", "build", "runner.log")


def team_id():
    """Team from $IPADPILOT_TEAM, else the first team Xcode knows about (Settings > Accounts)."""
    if os.environ.get("IPADPILOT_TEAM"):
        return os.environ["IPADPILOT_TEAM"]
    path = os.path.expanduser("~/Library/Preferences/com.apple.dt.xcodebuild.plist")
    try:
        teams = plistlib.load(open(path, "rb")).get("IDEProvisioningTeamByIdentifier", {})
    except OSError:
        teams = {}
    for entries in teams.values():
        for t in entries:
            return t["teamID"]
    raise RunnerError("No signing team. Add an Apple ID in Xcode > Settings > Accounts, "
                      "or set IPADPILOT_TEAM.")


def build(udid):
    team = team_id()
    cmd = ["xcodebuild", "build-for-testing", "-project", PROJECT, "-scheme", "iPadAgentRunner",
           "-destination", f"id={udid}", "-derivedDataPath", DERIVED,
           "-allowProvisioningUpdates", "-allowProvisioningDeviceRegistration",
           f"DEVELOPMENT_TEAM={team}", f"PRODUCT_BUNDLE_IDENTIFIER=io.ipadctl.{team.lower()}.runner",
           "ALWAYS_SEARCH_USER_PATHS=NO"]
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        errs = [l for l in r.stdout.splitlines() if "error" in l.lower()][:5]
        raise RunnerError("runner build failed:\n" + "\n".join(errs))
    return xctestrun()


def xctestrun():
    runs = sorted(glob.glob(os.path.join(DERIVED, "Build", "Products", "*.xctestrun")), key=os.path.getmtime)
    if not runs:
        raise RunnerError("runner not built yet; see 'One-time setup' step 3 in README.md")
    return runs[-1]


def alive(udid):
    try:
        post(udid, "status", timeout=5)
        return True
    except Exception:  # noqa: BLE001
        return False


def start(udid, wait=90):
    if alive(udid):
        return "already running"
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    log = open(LOG, "w")
    subprocess.Popen(["xcodebuild", "test-without-building", "-xctestrun", xctestrun(),
                      "-destination", f"id={udid}",
                      "-only-testing:iPadAgentRunner/AgentRunner/testServe"],
                     stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    deadline = time.time() + wait
    while time.time() < deadline:
        if alive(udid):
            return "started"
        text = open(LOG, errors="replace").read()
        if "TEST EXECUTE FAILED" in text or "Testing failed" in text:
            if "not trusted" in text or "explicitly trusted" in text:
                raise RunnerError("iPad blocks the runner until you trust it: Settings > General > "
                                  "VPN & Device Management > your Apple Development certificate > Trust.")
            if "Developer Mode" in text:
                raise RunnerError("Turn on Developer Mode: Settings > Privacy & Security > Developer Mode.")
            if "locked" in text.lower():
                raise RunnerError("Unlock the iPad, then retry.")
            reason = re.findall(r"Failure Reason: (.*)", text) or re.findall(r"error: (.*)", text)
            raise RunnerError("runner failed to start: " + (reason[0] if reason else "see build/runner.log"))
        time.sleep(1)
    raise RunnerError(f"runner did not answer within {wait}s; see build/runner.log")


def stop():
    subprocess.run(["pkill", "-f", "test-without-building.*iPadAgentRunner"], capture_output=True)
