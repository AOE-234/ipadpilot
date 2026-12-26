"""Independent, read-only views of device state that do not go through the XCTest runner.

These are the referees: SpringBoard's own icon-layout record (lockdown springboardservices),
the installed-app registry (installation_proxy), and Apple's devicectl screenshot.
Deliberately absent: setIconState. Pushing a layout makes SpringBoard add every App-Library-only
app to new Home Screen pages (observed on iPadOS 27.2), so layout changes go through touch only.
"""
import asyncio
import os
import subprocess
import tempfile

from pymobiledevice3.lockdown import create_using_usbmux
from pymobiledevice3.services.installation_proxy import InstallationProxyService
from pymobiledevice3.services.springboard import SpringBoardServicesService


async def _lockdown(udid):
    return await create_using_usbmux(serial=udid)


def app_catalog(udid):
    """bundleId -> display name for launchable apps (excludes hidden system bundles)."""
    async def go():
        apps = await InstallationProxyService(lockdown=await _lockdown(udid)).get_apps(
            application_type="Any", calculate_sizes=False)
        out = {}
        for bid, a in apps.items():
            if "hidden" in (a.get("SBAppTags") or []):
                continue
            out[bid] = a.get("CFBundleDisplayName") or a.get("CFBundleName") or bid
        return out
    return asyncio.run(go())


def icon_state(udid):
    async def go():
        return await SpringBoardServicesService(await _lockdown(udid)).get_icon_state()
    return asyncio.run(go())


def _ident(icon):
    if icon.get("listType") == "folder" or ("iconLists" in icon and icon.get("displayName") and not icon.get("bundleIdentifier")):
        return {"folder": icon.get("displayName"),
                "pages": [[_ident(i) for i in page] for page in icon.get("iconLists", [])]}
    if "gridSize" in icon or icon.get("iconType") == "custom":
        return {"widget": icon.get("containerBundleIdentifier") or icon.get("bundleIdentifier"),
                "size": icon.get("gridSize")}
    return icon.get("bundleIdentifier") or icon.get("displayIdentifier")


def home_layout(udid):
    """{'dock': [...], 'pages': [[...], ...]} of bundle ids / folders / widgets, in SpringBoard order."""
    st = icon_state(udid)
    return {"dock": [_ident(i) for i in st[0]], "pages": [[_ident(i) for i in p] for p in st[1:]]}


def locate(layout, bundle):
    """('dock'|page_number, index) for a bundle id at top level, or None."""
    if bundle in layout["dock"]:
        return ("dock", layout["dock"].index(bundle))
    for p, page in enumerate(layout["pages"], 1):
        if bundle in page:
            return (p, page.index(bundle))
    return None


def devicectl_screenshot(udid):
    """Screenshot via Apple's CoreDevice path (independent of the runner). Returns a PIL image."""
    from PIL import Image
    fd, path = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    try:
        subprocess.run(["xcrun", "devicectl", "device", "capture", "screenshot", "--device", udid,
                        "--destination", path], capture_output=True, check=True, timeout=60)
        im = Image.open(path)
        im.load()
        return im
    finally:
        os.unlink(path)
