"""Outside check for perception: does each listed Home Screen icon's box actually contain that app's icon?

Sources are independent of the runner: icon artwork from SpringBoard (lockdown springboardservices)
and the screen from Apple's devicectl. Score = best normalized cross-correlation of the icon
artwork inside the claimed box (1.0 = identical pixels).
"""
import asyncio, io, json, sys, os
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import numpy as np
from PIL import Image
import oracle
from device import Device
from pymobiledevice3.services.springboard import SpringBoardServicesService

def ncc_best(region, tmpl, step=2):
    th, tw = tmpl.shape; t = (tmpl - tmpl.mean()) / (tmpl.std() + 1e-6); best = -1
    for y in range(0, region.shape[0] - th + 1, step):
        for x in range(0, region.shape[1] - tw + 1, step):
            w = region[y:y+th, x:x+tw]; s = w.std()
            if s < 1e-3: continue
            best = max(best, float(((w - w.mean()) / s * t).mean()))
    return best

def main(udid):
    d = Device(udid); d.ensure()
    fg, els = d.elements()
    assert fg == ["com.apple.springboard"], "go to the Home Screen first"
    shot = oracle.devicectl_screenshot(udid).convert("L")
    scale = shot.width / d.visual[0]
    names = {}
    for b, n in d.catalog.items(): names.setdefault(n, []).append(b)
    async def icons(bids):
        sb = SpringBoardServicesService(await oracle._lockdown(udid)); out = {}
        for b in bids: out[b] = await sb.get_icon_pngdata(b)
        return out
    icon_els = [e for e in els if e["type"] == "icon" and len(names.get(e["label"], [])) == 1]
    art = asyncio.run(icons([names[e["label"]][0] for e in icon_els]))
    rows = []
    for e in icon_els:
        b = names[e["label"]][0]; x, y, w, h = e["box"]
        side = round(83.5 * scale * 0.5)                     # icon art at SpringBoard's icon size, 2x downscaled
        tmpl = np.asarray(Image.open(io.BytesIO(art[b])).convert("L").resize((side, side)), np.float32)
        pad = 12 * scale
        reg = shot.crop((int((x) * scale - pad), int(y * scale - pad), int((x + w) * scale + pad), int((y + h) * scale + pad)))
        reg = np.asarray(reg.resize((reg.width // 2, reg.height // 2)), np.float32)
        rows.append((e["label"], round(ncc_best(reg, tmpl), 3)))
    s = np.array([r[1] for r in rows])
    print(json.dumps({"icons_checked": len(rows), "median_ncc": float(np.median(s)), "min_ncc": float(s.min()),
                      "frac_ncc_ge_0.7": float((s >= 0.7).mean()), "worst": sorted(rows, key=lambda r: r[1])[:5]}, indent=1))
    return rows

if __name__ == "__main__":
    import os
    udid = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("IPADPILOT_UDID", "")
    if not udid:
        sys.exit("Usage: grounding.py <UDID> (or set IPADPILOT_UDID)")
    main(udid)


def null_control(udid):
    """Same score with labels shuffled (each icon's art searched in its neighbour's box)."""
    import random
    d = Device(udid); d.ensure(); _, els = d.elements()
    shot = oracle.devicectl_screenshot(udid).convert("L"); scale = shot.width / d.visual[0]
    names = {}
    for b, n in d.catalog.items(): names.setdefault(n, []).append(b)
    icon_els = [e for e in els if e["type"] == "icon" and len(names.get(e["label"], [])) == 1]
    async def icons(bids):
        sb = SpringBoardServicesService(await oracle._lockdown(udid)); return {b: await sb.get_icon_pngdata(b) for b in bids}
    art = asyncio.run(icons([names[e["label"]][0] for e in icon_els]))
    rot = icon_els[1:] + icon_els[:1]
    s = []
    for e, wrong in zip(icon_els, rot):
        b = names[e["label"]][0]; x, y, w, h = wrong["box"]; side = round(83.5 * scale * 0.5); pad = 12 * scale
        tmpl = np.asarray(Image.open(io.BytesIO(art[b])).convert("L").resize((side, side)), np.float32)
        reg = shot.crop((int(x * scale - pad), int(y * scale - pad), int((x + w) * scale + pad), int((y + h) * scale + pad)))
        s.append(ncc_best(np.asarray(reg.resize((reg.width // 2, reg.height // 2)), np.float32), tmpl))
    s = np.array(s)
    print(json.dumps({"null_median_ncc": round(float(np.median(s)), 3), "null_max_ncc": round(float(s.max()), 3),
                      "null_frac_ge_0.7": float((s >= 0.7).mean())}))
