"""Pixel referee for the Home Screen: which app is in each slot, judged from Apple's devicectl
screenshot and SpringBoard's icon artwork (not from the accessibility tree or the icon-state
service, which on iPadOS 27.2 lags behind in-session reorders).

identify_page() returns the slot-ordered bundle ids of the visible page plus, per slot, the
match score and the margin over the runner-up icon, so weak calls are visible.
"""
import asyncio
import io
import os
import sys

import numpy as np
from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import oracle  # noqa: E402
from device import Device  # noqa: E402
from pymobiledevice3.services.springboard import SpringBoardServicesService  # noqa: E402

S = 40  # comparison resolution (px)
_ART = {}


def _vec(im):
    a = np.asarray(im.convert("L").resize((S, S), Image.LANCZOS), np.float32).ravel()
    return (a - a.mean()) / (a.std() + 1e-6)


def artwork(udid, bundles):
    missing = [b for b in bundles if b not in _ART]

    async def go():
        sb = SpringBoardServicesService(await oracle._lockdown(udid))
        for b in missing:
            try:
                png = await sb.get_icon_pngdata(b)
                if png:
                    _ART[b] = _vec(Image.open(io.BytesIO(png)))
            except Exception:  # noqa: BLE001 - some bundles have no icon
                pass
    if missing:
        asyncio.run(go())
    return {b: _ART[b] for b in bundles if b in _ART}


def identify_page(dev: Device, icon_side=83.5):
    """Return [(slot_center, best_bundle, score, margin)] for icons on the visible Home Screen page."""
    fg, els = dev.elements()
    if fg != ["com.apple.springboard"]:
        raise RuntimeError("Home Screen is not in front")
    shot = oracle.devicectl_screenshot(dev.udid)
    k = shot.width / dev.visual[0]
    art = artwork(dev.udid, list(dev.catalog))
    names, mat = list(art), np.stack(list(art.values()))
    out = []
    for e in els:
        if e["type"] != "icon":
            continue
        x, y, w, h = e["box"]
        cx = x + w / 2
        top = y + 2  # icon art sits at the top of the icon+label box, centered horizontally
        crop = shot.crop((int((cx - icon_side / 2) * k), int(top * k),
                          int((cx + icon_side / 2) * k), int((top + icon_side) * k)))
        scores = mat @ _vec(crop) / (S * S)
        order = np.argsort(scores)[::-1]
        out.append((e["center"], names[order[0]], float(scores[order[0]]),
                    float(scores[order[0]] - scores[order[1]]), e["label"]))
    out.sort(key=lambda r: (round(r[0][1] / 40), r[0][0]))  # row-major order
    return out


if __name__ == "__main__":
    import os
    udid = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("IPADPILOT_UDID", "")
    if not udid:
        sys.exit("Usage: visual_layout.py <UDID> (or set IPADPILOT_UDID)")
    d = Device(udid)
    d.ensure()
    rows = identify_page(d)
    agree = 0
    for c, b, s, m, label in rows:
        ok = d.catalog.get(b) == label
        agree += ok
        print(f"{str(c):12s} {b:40s} score={s:.2f} margin={m:.2f} ax_label={label!r} {'' if ok else '<-- DISAGREE'}")
    print(f"pixel identity agrees with accessibility label on {agree}/{len(rows)} slots")
