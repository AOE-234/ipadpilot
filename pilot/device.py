"""Host-side device model: geometry, perception, gestures, closed-loop settling, and safety.

Coordinate spaces (all measured on an iPad Pro 13" M4, iPadOS 27.2):
  native  - portrait framebuffer space (1032x1376 pt). XCUIScreen screenshots and SpringBoard's
            accessibility frames come back in this space even when the iPad is in landscape.
  visual  - what a person sees (1376x1032 pt in landscape). App accessibility frames and gesture
            coordinates use this space. Everything exposed to the model is in visual points.
"""
import io
import re
import subprocess
import time

import numpy as np
from PIL import Image, ImageDraw, ImageFont

import oracle
from transport import RunnerError, post

SPRINGBOARD = "com.apple.springboard"

# XCUIElement.ElementType raw values -> names (public XCTest enum order).
TYPE_NAMES = ("any other application group window sheet drawer alert dialog button radioButton "
              "radioGroup checkBox disclosureTriangle popUpButton comboBox menuButton toolbarButton "
              "popover keyboard key navigationBar tabBar tabGroup toolbar statusBar table tableRow "
              "tableColumn outline outlineRow browser collectionView slider pageIndicator "
              "progressIndicator activityIndicator segmentedControl picker pickerWheel switch toggle "
              "link image icon searchField scrollView scrollBar staticText textField secureTextField "
              "datePicker textView menu menuItem menuBar menuBarItem map webView incrementArrow "
              "decrementArrow timeline ratingIndicator valueIndicator splitGroup splitter "
              "relevanceIndicator colorWell helpTag matte dockItem ruler rulerMarker grid "
              "levelIndicator cell layoutArea layoutItem handle stepper tab touchBar statusItem").split()
T = {n: i for i, n in enumerate(TYPE_NAMES)}
INTERACTIVE = {T[n] for n in ("button cell textField secureTextField searchField switch toggle slider "
                              "link icon tab segmentedControl menuItem textView pickerWheel stepper "
                              "pageIndicator").split()}
KEYBOARDISH = {T["keyboard"], T["key"]}
ALERTISH = {T["alert"], T["sheet"], T["dialog"]}

# Labels that need a human's OK before the agent may tap them.
RISKY = re.compile(r"\b(delete|erase|uninstall|remove( app| from home screen)?|reset|factory|"
                   r"buy|purchase|pay|subscribe|checkout|place order|apple pay|"
                   r"send|post|publish|sign out|log out)\b|^(get|install)\b", re.I)


NOISE = {"label-view", "StatusBarLegibilityShadow", " "}


def is_risky(label):
    """Risky-label test that also catches camelCase/snake_case identifiers like 'DeleteButton'."""
    words = re.sub(r"(?<=[a-z])(?=[A-Z])|[_\-]+", " ", label or "")
    return bool(RISKY.search(words))


def type_name(t):
    return TYPE_NAMES[t] if 0 <= t < len(TYPE_NAMES) else f"type{t}"


class Device:
    def __init__(self, udid, confirm="dialog", trace=None):
        self.udid = udid
        self.confirm = confirm          # dialog | allow | deny  (risky-tap policy)
        self.trace = trace
        self.native = None              # (w, h) points, portrait
        self.rot = None                 # CCW degrees to turn native into visual
        self.catalog = None             # bundleId -> display name
        self.last_elements = []         # most recent list_elements() result
        self.last_frame = None          # small grayscale of the last screenshot
        self._fg_cache = None

    # ---------------------------------------------------------------- geometry
    @staticmethod
    def _status_bar(nodes):
        return next((n for n in nodes if n["t"] == T["statusBar"] and n["f"][2] * n["f"][3] > 0), None)

    def _calibrate(self, sb_nodes=None):
        """Find the native->visual rotation from SpringBoard's status bar.

        The root frame is not trustworthy (observed: root says 1376x1032 while every child is in
        portrait space), so only the status bar's shape and edge are used. A vertical bar means
        the frames are portrait/native and the bar's edge tells which way the screen is turned.
        """
        if sb_nodes is None:
            sb_nodes = self.post("tree", bundleId=SPRINGBOARD, maxDepth=60)["nodes"]
        rw, rh = sb_nodes[0]["f"][2], sb_nodes[0]["f"][3]
        self.native = (min(rw, rh), max(rw, rh))
        bar = self._status_bar(sb_nodes)
        rot = None
        if bar:
            x, y, w, h = bar["f"]
            if h > w:
                rot = 90 if x > self.native[0] / 2 else 270
            elif y > self.native[1] / 2:
                rot = 180
        if rot is None:  # bar horizontal at the top, or missing: trust the device orientation
            o = self.post("orientation")
            rot = {1: 0, 3: 90, 4: 270, 2: 180}.get(o, self.rot or 0)
        self.rot = rot
        return rot

    def _frames_native(self, nodes):
        """Are this tree's frames in native (portrait) space rather than what the user sees?"""
        if self.rot == 0:
            return False
        bar = self._status_bar(nodes)
        if bar:
            x, y, w, h = bar["f"]
            if self.rot == 180:
                return y > self.native[1] / 2
            return h > w
        if self.rot == 180:
            return False
        short = self.native[0] + 8   # evidence: boxes reaching past the short side along x or y
        wide = sum(1 for n in nodes if n["f"][2] * n["f"][3] > 0 and n["f"][0] + n["f"][2] > short)
        tall = sum(1 for n in nodes if n["f"][2] * n["f"][3] > 0 and n["f"][1] + n["f"][3] > short)
        return tall > wide

    @property
    def visual(self):
        w, h = self.native
        return (h, w) if self.rot in (90, 270) else (w, h)

    def n2v_point(self, x, y):
        W, H = self.native
        return {0: (x, y), 90: (y, W - x), 270: (H - y, x), 180: (W - x, H - y)}[self.rot]

    def n2v_box(self, f):
        x, y, w, h = f
        (ax, ay), (bx, by) = self.n2v_point(x, y), self.n2v_point(x + w, y + h)
        return [min(ax, bx), min(ay, by), abs(bx - ax), abs(by - ay)]

    # ---------------------------------------------------------------- plumbing
    def post(self, op, **kw):
        return post(self.udid, op, **kw)

    def ensure(self):
        if self.native is None:
            self._calibrate()
        if self.catalog is None:
            self.catalog = oracle.app_catalog(self.udid)

    # ---------------------------------------------------------------- perception
    def foreground(self):
        self.ensure()
        cands = list(self.catalog)
        if self._fg_cache in cands:  # check the last answer first; cheap and usually right
            cands.remove(self._fg_cache)
            cands.insert(0, self._fg_cache)
        fg = self.post("foreground", candidates=cands)
        self._fg_cache = fg[0] if fg else None
        return fg or [SPRINGBOARD]

    def screenshot(self, max_side=None):
        """Visual-orientation PIL image, one pixel per point unless max_side is smaller."""
        self.ensure()
        im = Image.open(io.BytesIO(self.post("screenshot")))
        if self.rot:
            im = im.rotate(self.rot, expand=True)
        im = im.resize(self.visual, Image.LANCZOS)
        if max_side and max(im.size) > max_side:
            s = max_side / max(im.size)
            im = im.resize((round(im.size[0] * s), round(im.size[1] * s)), Image.LANCZOS)
        self.last_frame = _small(im)
        return im

    def tree(self, bundle):
        """Accessibility nodes for one app, frames converted to visual points."""
        self.ensure()
        nodes = self.post("tree", bundleId=bundle, maxDepth=80)["nodes"]
        if bundle == SPRINGBOARD:
            self._calibrate(nodes)
        rotated = self._frames_native(nodes)
        for n in nodes:  # parents come before children, so one pass marks keyboard descendants
            n["kb"] = n["t"] == T["keyboard"] or (n["p"] >= 0 and nodes[n["p"]].get("kb", False))
        for n in nodes:
            n["app"] = bundle
            if rotated:
                n["f"] = self.n2v_box(n["f"])
        return nodes

    def elements(self, include_keyboard=False, query=None):
        """Numbered, on-screen, human-meaningful elements of what is in front (plus system alerts)."""
        fg = self.foreground()
        nodes = []
        for b in fg:
            if b != SPRINGBOARD:
                nodes += self.tree(b)
        sb = self.tree(SPRINGBOARD)
        if fg == [SPRINGBOARD]:
            nodes += sb
        else:  # alerts and sheets owned by SpringBoard float above apps
            keep = _subtrees(sb, lambda n: n["t"] in ALERTISH)
            nodes += [sb[i] for i in sorted(keep)]
        vw, vh = self.visual
        out, seen, pool = [], set(), []
        for n in nodes:
            x, y, w, h = n["f"]
            cx0, cy0, cx1, cy1 = max(x, 0), max(y, 0), min(x + w, vw), min(y + h, vh)
            if cx1 - cx0 < 2 or cy1 - cy0 < 2:
                continue  # off-screen or zero-size
            label = n.get("l") or n.get("ph") or (n.get("id") if n["t"] in INTERACTIVE else "") or ""
            if label in NOISE:
                continue
            box = [round(v) for v in (cx0, cy0, cx1 - cx0, cy1 - cy0)]
            if label and n["t"] not in (T["application"], T["window"]):
                # every visible labeled node can be the thing a tap lands on, listed or not
                pool.append({"type": type_name(n["t"]), "label": label, "box": box, "app": n["app"],
                             "keyboard": n["kb"], "secure": n["t"] == T["secureTextField"]})
            if n["kb"] and not include_keyboard:
                continue
            if not label and n["t"] not in INTERACTIVE | {T["key"]}:
                continue
            if n["t"] in (T["application"], T["window"]):
                continue
            cx, cy = round((cx0 + cx1) / 2), round((cy0 + cy1) / 2)
            key = (label, cx // 6, cy // 6)
            if key in seen:  # same label at the same place: a nested duplicate
                continue
            seen.add(key)
            e = {"type": type_name(n["t"]), "label": label, "center": (cx, cy),
                 "box": box, "app": n["app"], "keyboard": n["kb"]}
            for k, name in (("v", "value"), ("dis", "disabled"), ("sel", "selected")):
                if k in n:
                    e[name] = n[k]
            e["secure"] = n["t"] == T["secureTextField"]
            e["system_alert"] = n["app"] == SPRINGBOARD and fg != [SPRINGBOARD]
            out.append(e)
        if query:
            q = query.lower()
            out = [e for e in out if q in e["label"].lower() or q in str(e.get("value", "")).lower()]
        for i, e in enumerate(out, 1):
            e["n"] = i
        self.last_elements = out
        self.hit_pool = pool
        return fg, out

    def hit(self, x, y, elements=None):
        """Smallest visible labeled element whose box contains (x, y), listed or not."""
        els = getattr(self, "hit_pool", None) or (elements if elements is not None else self.last_elements)
        best = None
        for e in els:
            bx, by, bw, bh = e["box"]
            if bx <= x <= bx + bw and by <= y <= by + bh and (best is None or bw * bh < best["box"][2] * best["box"][3]):
                best = e
        return best

    # ---------------------------------------------------------------- safety
    def check_risky(self, target, action):
        if not target:
            return
        if target.get("secure") and action == "type":
            raise RunnerError("Refused: typing into a password field. The user must enter credentials themselves.")
        if action == "type" or target.get("keyboard") or target.get("type") == "key" or not is_risky(target["label"]):
            return
        if self.confirm == "allow":
            return
        if self.confirm == "deny" or not _ask_human(f"Allow the AI agent to {action} “{target['label']}” "
                                                    f"({target['type']}) on your iPad?"):
            raise RunnerError(f"Blocked: “{target['label']}” looks destructive or spends money/sends something, "
                              "and the person at the Mac did not approve it. Ask the user before trying again.")

    # ---------------------------------------------------------------- actions
    def resolve(self, x=None, y=None, element=None):
        """Turn an element number or a point into (x, y, target element)."""
        if element is not None:
            prev = next((e for e in self.last_elements if e["n"] == element), None)
            if prev is None:
                raise RunnerError(f"No element #{element}; call list_elements first.")
            _, fresh = self.elements()   # positions may have moved since the list was taken
            match = [e for e in fresh if e["label"] == prev["label"] and e["type"] == prev["type"]]
            if not match:
                raise RunnerError(f"Element #{element} “{prev['label']}” is no longer on screen.")
            e = min(match, key=lambda e: abs(e["center"][0] - prev["center"][0]) + abs(e["center"][1] - prev["center"][1]))
            return e["center"][0], e["center"][1], e
        if x is None or y is None:
            raise RunnerError("Give either x and y, or an element number.")
        vw, vh = self.visual
        if not (0 <= x <= vw and 0 <= y <= vh):
            raise RunnerError(f"Point ({x}, {y}) is outside the screen ({vw}x{vh} points).")
        _, els = self.elements()
        return x, y, self.hit(x, y)

    def gesture(self, op, **kw):
        """Run a gesture anchored on the front app, falling back to SpringBoard; never tap rotated."""
        fg = (self._fg_cache or SPRINGBOARD)
        anchors = [fg, SPRINGBOARD] if fg != SPRINGBOARD else [SPRINGBOARD]
        last = None
        for a in anchors:
            try:
                return self.post(op, anchor=a, space=list(self.visual), **kw)
            except RunnerError as e:
                last = e
                if "anchor-orientation-mismatch" not in str(e):
                    raise
        raise RunnerError(f"Could not find a correctly oriented coordinate anchor ({last}). Try again.")

    def settle(self, before, timeout=3.0):
        """Poll until the screen stops changing. Returns (fraction of screen changed, image)."""
        t0, prev, stable, im = time.time(), None, 0, None
        time.sleep(0.25)
        while time.time() - t0 < timeout:
            im = self.screenshot()
            cur = self.last_frame
            if prev is not None and np.abs(cur - prev).mean() < 0.8:
                stable += 1
                if stable >= 1:
                    break
            else:
                stable = 0
            prev = cur
        changed = float((np.abs(self.last_frame - before) > 12).mean()) if before is not None else None
        return changed, im


def _small(im):
    return np.asarray(im.convert("L").resize((172, 129)), dtype=np.float32)


def _subtrees(nodes, pred):
    roots = {i for i, n in enumerate(nodes) if pred(n)}
    keep = set(roots)
    for i, n in enumerate(nodes):
        p = n["p"]
        while p >= 0:
            if p in roots:
                keep.add(i)
                break
            p = nodes[p]["p"]
    return keep


def _ask_human(question):
    """Native macOS dialog on the Mac. Default button is Deny; no answer in 60 s means Deny."""
    script = (f'display dialog {_as(question)} with title "iPad Pilot safety check" '
              'buttons {"Deny", "Allow"} default button "Deny" cancel button "Deny" giving up after 60 '
              'with icon caution')
    r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    return r.returncode == 0 and "button returned:Allow" in r.stdout and "gave up:true" not in r.stdout


def _as(s):
    return '"' + s.replace("\\", "\\\\").replace('"', '\\"') + '"'


def draw_marks(im, elements):
    """Set-of-marks overlay: numbered boxes so a vision model can refer to elements by number."""
    im = im.convert("RGB")
    d = ImageDraw.Draw(im)
    try:
        font = ImageFont.truetype("/System/Library/Fonts/Supplemental/Arial Bold.ttf", 15)
    except OSError:
        font = ImageFont.load_default()
    for e in elements:
        x, y, w, h = e["box"]
        col = (255, 40, 40) if is_risky(e["label"]) else (0, 170, 255)
        d.rectangle([x, y, x + w, y + h], outline=col, width=2)
        tag = str(e["n"])
        tw = d.textlength(tag, font=font)
        d.rectangle([x, y, x + tw + 6, y + 18], fill=col)
        d.text((x + 3, y + 1), tag, fill=(255, 255, 255), font=font)
    return im
