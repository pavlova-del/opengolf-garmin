#!/usr/bin/env python3
"""Draw maps for courses that OpenStreetMap has only as numbered hole lines.

    python3 tools/draw_maps.py way/27787649 ...     draft these courses
    python3 tools/draw_maps.py --missing            draft every such course the live server has been asked for
    python3 tools/draw_maps.py --approve way/...    put a checked draft into server/drawn/

Tested on 286 holes of 27 courses with their real fairways hidden: overlap 0.59 with the lines as
mapped (a plain strip gets the same) and 0.44 with lines straightened to two points (strip 0.27).
Holes listed as doubts matched 0.33, the others 0.53.

Drafts go to drafts/<id>/ with a picture and a list of doubts. Nothing is used by the server until a
person or an assistant has looked at the picture and approved it. Everything comes from OpenStreetMap
and free Sentinel-2 photos (10 m pixels); needs numpy, opencv-python and requests.
"""
import argparse
import concurrent.futures as cf
import json
import math
import os
import re
import sys
import tempfile

import cv2
import numpy as np
import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import extract_course as X  # noqa: E402
from server import app, drawn  # noqa: E402

DRAFTS = os.path.join(ROOT, "drafts")
LIVE = "https://opengolf-api.onrender.com"
STAC = "https://planetarycomputer.microsoft.com/api/"
CREDIT = "modified Copernicus Sentinel data"
UA = {"User-Agent": "opengolf-draw-maps/1.0"}
M = 2.0               # metres per pixel of the working grid
STEP = 4.0            # metres between samples along a hole
GREEN_R, TEE_R = 11.5, 5
SIDE = 44             # how far to the side of the hole line a fairway may run
WEAK = 0.6            # grass score below this somewhere along a trace: look twice (matched 0.3, not 0.5)


class Course:
    """One course on a 2 m grid, with the photo stack once loaded."""

    def __init__(self, osm_id, service=None):
        self.id = osm_id
        svc = service or app.CourseService(cache_dir=tempfile.mkdtemp(), ai_url="")
        kind, num = osm_id.split("/")
        self.course, self.feats = svc._fetch_osm_course(kind, num)
        self.name = self.course["tags"].get("name", osm_id)
        self.bundle = svc.build_bundle(osm_id, self.course, self.feats)
        self.holes = {h["n"]: h for h in self.bundle["course"]["holes"]}
        lines = {}
        for f in self.feats:
            m = re.match(r"\d+", f["tags"].get("ref", "")) if f["tags"].get("golf") == "hole" and f["type"] == "way" else None
            if m and int(m.group()) in self.holes:
                line = X.rings_ll(f)[0]
                h = self.holes[int(m.group())]
                if len(line) >= 2 and drawn._metres(line[0], [v / 1e6 for v in h["tee"]]) < 3:
                    lines[int(m.group())] = line      # same direction and same line as the server uses
        self.lines_ll = lines
        pts = [p for ln in lines.values() for p in ln]
        if not pts:
            raise LookupError("no numbered hole lines")
        la, lo = [p[0] for p in pts], [p[1] for p in pts]
        k = 111195 * math.cos(math.radians(sum(la) / len(la)))
        self.S, self.N = min(la) - 150 / 111195, max(la) + 150 / 111195
        self.W, self.E = min(lo) - 150 / k, max(lo) + 150 / k
        self.w, self.h = round((self.E - self.W) * k / M), round((self.N - self.S) * 111195 / M)
        self.lines = {n: np.array([self.px(p) for p in ln]) for n, ln in lines.items()}
        z = np.zeros((self.h, self.w), np.uint8)
        for ln in self.lines.values():
            cv2.polylines(z, [np.int32(ln)], False, 1, int(100 / M))
        self.near = z > 0

    def px(self, p):
        return ((p[1] - self.W) / (self.E - self.W) * self.w, (self.N - p[0]) / (self.N - self.S) * self.h)

    def ll(self, ring):
        return [[round(float(self.N - y / self.h * (self.N - self.S)), 6),
                 round(float(self.W + x / self.w * (self.E - self.W)), 6)] for x, y in ring]

    def rings(self, want):
        return [np.array([self.px(p) for p in r]) for f in self.feats if want(f["tags"]) for r in X.rings_ll(f) if len(r) >= 3]

    def mask(self, rings, s=1):
        z = np.zeros((self.h * s, self.w * s), np.uint8)
        for r in rings:
            cv2.fillPoly(z, [np.int32(np.asarray(r) * s)], 1)
        return z > 0

    # ------------------------------------------------------------- photos --
    def load_photos(self, folder, most=34):
        path = os.path.join(folder, "photos.npz")
        if os.path.exists(path):
            d = np.load(path)
            med = d["med"]
            self.scenes = int(d["n"])
        else:
            med, self.scenes = self._stack(most)
            np.savez_compressed(path, med=med, n=self.scenes)
        med = med.astype(np.float32)
        self.nir, self.red, self.grn = [med[..., i] / 255 * k for i, k in enumerate((5000, 2000, 2000))]
        self.water = self.mask(self.rings(drawn._is_water))
        self.shift, self.shift_from = self._line_up()
        move = np.float32([[1, 0, -self.shift[0] / M], [0, 1, -self.shift[1] / M]])
        self.nir, self.red, self.grn = [cv2.warpAffine(a, move, (self.w, self.h), borderMode=cv2.BORDER_REFLECT)
                                        for a in (self.nir, self.red, self.grn)]
        nir, red, grn = [cv2.GaussianBlur(a, (0, 0), 1.6) for a in (self.nir, self.red, self.grn)]
        ndvi = (nir - red) / (nir + red + 1)
        z = lambda a: (a - np.median(a[self.near])) / (a[self.near].std() + 1e-6)
        self.grass = (z(nir) + z(grn) + .7 * z(ndvi)).astype(np.float32)
        self.grass[self.water] = -4

    def _stack(self, most):
        box = [self.W, self.S, self.E, self.N]
        q = {"collections": ["sentinel-2-l2a"], "bbox": box, "limit": 200, "datetime": "2025-01-01T00:00:00Z/..",
             "query": {"eo:cloud_cover": {"lt": 15}}}
        r = requests.post(STAC + "stac/v1/search", json=q, headers=UA, timeout=60)
        r.raise_for_status()
        found = sorted(r.json()["features"], key=lambda f: f["properties"]["eo:cloud_cover"])[:most]

        def get(f):
            p = [("collection", "sentinel-2-l2a"), ("item", f["id"]), ("assets", "B08"), ("assets", "B04"), ("assets", "B03"),
                 ("asset_as_band", "true"), ("rescale", "1000,6000"), ("rescale", "1000,3000"), ("rescale", "1000,3000"),
                 ("width", self.w), ("height", self.h), ("resampling", "bilinear"), ("coord_crs", "epsg:4326"), ("dst_crs", "epsg:4326")]
            try:
                b = requests.get(STAC + "data/v1/item/bbox/{},{},{},{}.png".format(*box), params=p, headers=UA, timeout=45)
                a = cv2.imdecode(np.frombuffer(b.content, np.uint8), cv2.IMREAD_UNCHANGED)
                if a is None or a.dtype != np.uint8 or a.ndim != 3 or (a.shape[2] == 4 and (a[..., 3] < 255).mean() > .01):
                    return None
                return a[..., 2::-1]
            except requests.RequestException:
                return None
        with cf.ThreadPoolExecutor(6) as ex:
            ok = [a for a in ex.map(get, found) if a is not None]
        if len(ok) < 4:
            raise LookupError(f"only {len(ok)} clean photos")
        red = np.median([a[..., 1] for a in ok], 0)
        good = [a for a in ok if np.abs(a[..., 1] - red).mean() < 28] or ok      # drops hidden cloud and haze
        ref = cv2.GaussianBlur(red.astype(np.float32), (0, 0), 3)
        out = []
        for a in good:
            (dx, dy), _ = cv2.phaseCorrelate(ref, cv2.GaussianBlur(a[..., 1].astype(np.float32), (0, 0), 3))
            if abs(dx) > 8 or abs(dy) > 8:
                dx = dy = 0
            out.append(cv2.warpAffine(a, np.float32([[1, 0, -dx], [0, 1, -dy]]), (self.w, self.h), borderMode=cv2.BORDER_REFLECT))
        return np.median(out, 0).astype(np.uint8), len(out)

    def _line_up(self):
        """Shift between photo and map, from the mapped lakes: infrared is darkest over water."""
        ys, xs = np.nonzero(cv2.erode(self.water.astype(np.uint8), np.ones((3, 3))))
        if len(ys) * M * M < 1500:
            return (0, 0), "not checked, too little mapped water"
        n = cv2.GaussianBlur(self.nir, (0, 0), 1)
        tries = [(n[np.clip(ys + b // 2, 0, self.h - 1), np.clip(xs + a // 2, 0, self.w - 1)].mean() + 3 * math.hypot(a, b), a, b)
                 for a in range(-14, 15, 2) for b in range(-14, 15, 2)]
        return min(tries)[1:], "mapped lakes"

    # ------------------------------------------------------------ fairway --
    def samples(self, n):
        line = self.lines[n]
        d = np.r_[0, np.cumsum(np.linalg.norm(np.diff(line, axis=0), axis=1))] * M
        s = np.arange(0, d[-1], STEP)
        return np.c_[np.interp(s, d, line[:, 0]), np.interp(s, d, line[:, 1])], s, d[-1]

    @staticmethod
    def sideways(p):
        t = np.array([p[min(i + 3, len(p) - 1)] - p[max(i - 3, 0)] for i in range(len(p))])
        t /= np.linalg.norm(t, axis=1)[:, None] + 1e-9
        return np.c_[-t[:, 1], t[:, 0]]

    def profile(self, p, nn, off):
        q = np.float32(p[:, None] + nn[:, None] * off[None, :, None] / M)
        return cv2.remap(self.grass, q[..., 0], q[..., 1], cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)

    def trace(self, n):
        """Follow the mown grass from about 105 m off the tee to the green."""
        p, s, length = self.samples(n)
        nn = self.sideways(p)
        off, wide = np.arange(-SIDE, SIDE + 1, 2.), np.arange(-SIDE - 30, SIDE + 31, 2.)
        pr = cv2.GaussianBlur(self.profile(p, nn, wide), (1, 5), 0)
        smooth = np.array([np.convolve(r, np.ones(11) / 11, "same") for r in pr])
        val = -smooth[:, 15:-15] + .04 * np.abs(off)[None]
        val = np.where((s > length - 30)[:, None] & (np.abs(off)[None] > 4), 9., val)
        val = np.where((s < 30)[:, None], .04 * np.abs(off)[None], val)
        turn = .05 * (off[:, None] - off[None]) ** 2
        c, back = val[0].copy(), []
        for i in range(1, len(p)):
            m = c[None] + turn
            j = m.argmin(1)
            back.append(j)
            c = m.min(1) + val[i]
        ks = [int(c.argmin())]
        for b in back[::-1]:
            ks.append(int(b[ks[-1]]))
        sm = lambda v, r=9: np.convolve(np.pad(v, r // 2, mode="edge"), np.ones(r) / r, "valid")[:len(p)]
        o = sm(off[ks[::-1]])
        at_limit = bool(np.abs(o).max() > SIDE - 4)
        if len(self.lines[n]) > 2:
            o = o / 2         # the mapper drew the bends, so trust the line as much as the photo
        left, right = [], []
        for i in range(len(p)):
            f = lambda d: np.interp(o[i] + d, wide, pr[i])
            mid = np.mean([f(-3), f(0), f(3)])
            for side, lst in ((1, left), (-1, right)):
                low, d = min(f(side * d) for d in range(10, 23, 2)), 7.
                while d < 17 and f(side * (d + 1)) > mid - .5 * max(mid - low, .6):
                    d += .5
                lst.append(d)
        l, r = [(sm(np.array(v), 13) + 13.5) / 2 for v in (left, right)]
        use = np.flatnonzero((s >= min(105, .38 * length)) & (s <= length - 6))
        at = lambda d: np.array([np.interp(o[i] + d, wide, pr[i]) for i in use])
        grass = at(0)
        clear = float((grass - .5 * (at(-24) + at(24))).mean())          # grass against both sides
        weak = float(np.percentile(grass, 10)) < WEAK or clear < 1.1
        return dict(p=p, nn=nn, o=o, l=l, r=r, use=use, s=s, weak=weak, at_limit=at_limit, length=length)

    def outline(self, t, use=None):
        i = t["use"] if use is None else use
        a = t["p"][i] + t["nn"][i] * (t["o"] + t["l"])[i][:, None] / M
        b = t["p"][i] + t["nn"][i] * (t["o"] - t["r"])[i][:, None] / M
        return np.vstack([a, b[::-1]])

    # -------------------------------------------------------------- ponds --
    def ponds(self):
        """Dark spots in infrared beside a hole. About 1 in 5 is only shade, so these are suggestions."""
        nir = cv2.GaussianBlur(self.nir, (0, 0), 1.5)
        zone = np.zeros((self.h, self.w), np.uint8)
        for ln in self.lines.values():
            cv2.polylines(zone, [np.int32(ln)], False, 1, int(80 / M))
        known = cv2.dilate(self.water.astype(np.uint8), np.ones((9, 9))) > 0
        mown = self.mask(self.rings(lambda t: t.get("golf") in ("fairway", "green", "tee")))
        lab = cv2.connectedComponents(((nir < 1500) & ~known).astype(np.uint8))[1]
        out = []
        for j in np.unique(lab[(zone > 0) & (lab > 0)]):
            m = lab == j
            if m.sum() * M * M < 250 or nir[m].min() > 800 or (m & mown).sum() > .1 * m.sum():
                continue
            m = cv2.morphologyEx(m.astype(np.uint8), cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
            cs, _ = cv2.findContours(cv2.resize(m, (self.w * 4, self.h * 4)), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
            if cs:
                c = max(cs, key=cv2.contourArea)
                ring = cv2.approxPolyDP(c.astype(np.float32), 4, True)[:, 0] / 4
                if len(ring) >= 4 and cv2.contourArea(ring) * M * M >= 200:
                    out.append(ring)
        return sorted(out, key=lambda r: -cv2.contourArea(r))


def draft(osm_id, folder=DRAFTS, ponds=(), pars=None, skip=(), plain=()):
    """Draw what is missing. Writes draft.json, notes.json, photo.png and watch.png; returns the notes."""
    c = Course(osm_id)
    out = os.path.join(folder, osm_id.replace("/", "_"))
    os.makedirs(out, exist_ok=True)
    c.load_photos(out)
    pars = pars or {}
    doubts, holes, traces = [], [], {}
    mapped = {k: [r for f in c.feats if f["tags"].get("golf") == k for r in X.rings_ll(f) if len(r) >= 3]
              for k in ("green", "tee", "fairway")}
    have = c.bundle["maps"]
    numbers = sorted(c.holes)
    if numbers != list(range(1, len(numbers) + 1)) or len(numbers) not in (9, 18, 27, 36):
        doubts.append(f"unusual hole numbers: {numbers}")
    if c.scenes < 8:
        doubts.append(f"only {c.scenes} clean photos")
    c.found = c.ponds()
    water = c.water | c.mask([c.found[i - 1] for i in ponds])
    circle = lambda at, r, k: [(at[0] + r / M * math.cos(a), at[1] + r / M * math.sin(a))
                               for a in np.linspace(0, 2 * math.pi, k, endpoint=False)]
    for n in numbers:
        h, line = c.holes[n], c.lines.get(n)
        if line is None:
            doubts.append(f"hole {n}: line not used (drawn backwards or doubled), left alone")
            continue
        s, has = {"n": n}, lambda k: drawn._is_mapped(k, c.lines_ll[n], mapped[k], [])
        tagged = any(f["tags"].get("golf") == "hole" and re.match(r"\d+", f["tags"].get("ref", "")) and
                     int(re.match(r"\d+", f["tags"]["ref"]).group()) == n and f["tags"].get("par", "").isdigit() for f in c.feats)
        par = pars.get(n) or h["par"] or 4
        if n in pars and not tagged:
            s["par"] = pars[n]
        elif not tagged and (200 < h["len"] < 250 or h["len"] > 400):
            doubts.append(f"hole {n}: par {h['par']} is guessed from {h['len']} m, check a card")
        if n in skip:
            continue
        if not has("green"):
            s["green"] = c.ll(circle(line[-1], GREEN_R, 16))
            x, y = np.int32(line[-1])
            if c.grass[max(y - 4, 0):y + 5, max(x - 4, 0):x + 5].mean() < -1:
                doubts.append(f"hole {n}: the line ends on something that isn't grass")
        if not has("tee"):
            s["tee"] = c.ll(circle(line[0], TEE_R, 8))
        if par > 3 and not has("fairway") and h["len"] > 180:
            t = traces[n] = c.trace(n)
            if n in plain:        # the reviewer found the photo misleading here
                t.update(o=np.zeros(len(t["p"])), l=np.full(len(t["p"]), 13.5), r=np.full(len(t["p"]), 13.5), weak=False, at_limit=False)
            mid = np.int32(t["p"] + t["nn"] * t["o"][:, None] / M)
            wet = np.flatnonzero(water[np.clip(mid[:, 1], 0, c.h - 1), np.clip(mid[:, 0], 0, c.w - 1)])
            use = t["use"]
            late = [k for k in wet if t["length"] - 90 < k * STEP]
            if late:
                use = use[use < late[0] - 2]       # stop short of water in front of the green
            if len(use) > 8:
                t["use"] = use
                s["fairway"] = c.ll(cv2.approxPolyDP(np.float32(c.outline(t)), .6, True)[:, 0])
            why = [w for w, bad in (("grass is patchy along the trace", t["weak"]),
                                    ("trace ran to the edge of the search", t["at_limit"])) if bad]
            if why:
                doubts.append(f"hole {n}: {' and '.join(why)}")
        if len(s) > 1:
            holes.append(s)
    masks = {n: c.mask([c.outline(t)]) for n, t in traces.items() if len(t["use"]) > 8}
    for a in masks:
        for b in masks:
            if a < b and (masks[a] & masks[b]).sum() > .15 * min(masks[a].sum(), masks[b].sum()):
                doubts.append(f"holes {a} and {b}: fairways overlap")
    d = {"id": osm_id, "name": c.name, "src": f"fairways from {CREDIT} 2025-2026", "holes": holes}
    if ponds:
        d["src"] = f"fairways and ponds from {CREDIT} 2025-2026"
        d["water"] = [c.ll(c.found[i - 1]) for i in ponds]
    text = json.dumps(d, separators=(",", ":"), ensure_ascii=False)
    text = text.replace('"water":', '\n"water":').replace('"holes":', '\n"holes":').replace('{"n":', '\n{"n":')
    with open(os.path.join(out, "draft.json"), "w", encoding="utf-8") as f:
        f.write(text + "\n")
    before = drawn._load
    drawn._load = lambda _id: d
    try:
        feats, _ = drawn.add_missing(osm_id, c.feats)
        new = app.CourseService.build_bundle(osm_id, c.course, feats)
    finally:
        drawn._load = before
    moved = [h["n"] for h, k in zip(c.bundle["course"]["holes"], new["course"]["holes"])
             if h["len"] != k["len"] or any(abs(p - q) > 2 for p, q in zip(h["m"] + h["tee"], k["m"] + k["tee"]))]
    if moved:
        doubts.append(f"distances changed on holes {moved}")
    photo(c, traces, ponds, os.path.join(out, "photo.png"))
    watch(new["maps"], new["course"]["holes"], os.path.join(out, "watch.png"))
    notes = {"id": osm_id, "name": c.name, "holes": len(numbers), "maps_before": len(have), "maps_after": len(new["maps"]),
             "photos": c.scenes, "lined_up_with": c.shift_from, "two_point_lines": [n for n in c.lines if len(c.lines[n]) == 2],
             "ponds_suggested": len(c.found), "ponds_used": list(ponds), "doubts": doubts}
    with open(os.path.join(out, "notes.json"), "w", encoding="utf-8") as f:
        json.dump(notes, f, indent=1, ensure_ascii=False)
    return notes


# ------------------------------------------------------------------ pictures --
def photo(c, traces, ponds, path):
    v = np.dstack([c.grn, c.red * .4 + c.nir * .2, c.red])
    lo, hi = np.percentile(v[c.near], [1, 99], axis=0)
    v = (np.clip((v - lo) / (hi - lo + 1), 0, 1) * 255).astype(np.uint8)
    k = max(1.5, min(3, 2400 / max(c.w, c.h)))
    v = cv2.resize(v, None, fx=k, fy=k, interpolation=cv2.INTER_CUBIC)
    draw = lambda r, col, th=1, shut=True: cv2.polylines(v, [np.int32(np.asarray(r) * k)], shut, col, th, cv2.LINE_AA)
    for want, col in ((drawn._is_water, (255, 120, 0)), (lambda t: t.get("golf") == "bunker", (120, 220, 255)),
                      (lambda t: t.get("golf") in ("fairway", "green"), (120, 255, 120))):
        for r in c.rings(want):
            draw(r, col)
    for i, r in enumerate(c.found, 1):
        draw(r, (255, 0, 255), 2 if i in ponds else 1)
        cv2.putText(v, f"P{i}", tuple(int(a * k) for a in r.mean(0)), 0, .6, (255, 0, 255), 2, cv2.LINE_AA)
    for t in traces.values():
        draw(c.outline(t), (0, 200, 255) if t["weak"] or t["at_limit"] else (255, 255, 255), 2)
    for n, ln in c.lines.items():
        draw(ln, (0, 255, 255), 1, False)
        cv2.circle(v, tuple(int(a * k) for a in ln[-1]), int(GREEN_R / M * k), (255, 255, 255), 1, cv2.LINE_AA)
        cv2.putText(v, str(n), tuple(int(a * k) + 4 for a in ln[0]), 0, .8, (0, 0, 255), 2, cv2.LINE_AA)
    cv2.imwrite(path, v)


def watch(maps, holes, path, cols=6):
    """Every hole map roughly as the watch draws it."""
    size = 260            # the maps come in pixels for a 260 px screen
    colour = {X.ROUGH: (20, 80, 35), X.FAIRWAY: (50, 170, 80), X.GREEN: (120, 255, 140), X.WATER: (255, 90, 30),
              X.BUNKER: (180, 240, 255), X.TEE: (90, 200, 120)}
    rows = -(-len(holes) // cols)
    im = np.full((rows * (size + 34) + 10, cols * (size + 14) + 14, 3), 60, np.uint8)
    for i, h in enumerate(holes):
        x, y = 14 + i % cols * (size + 14), 34 + i // cols * (size + 34)
        t = np.zeros((size, size, 3), np.uint8)
        m = maps.get(str(h["n"]))
        for kind, *pts in m["views"][0]["shapes"] if m else []:
            cv2.fillPoly(t, [np.int32(np.array(pts).reshape(-1, 2))], colour.get(kind, (200, 200, 200)))
        ring = np.zeros((size, size), np.uint8)
        cv2.circle(ring, (size // 2, size // 2), size // 2, 1, -1)
        im[y:y + size, x:x + size][ring > 0] = t[ring > 0]
        cv2.putText(im, f"{h['n']}  par {h['par']}  {h['len']} m" + ("" if m else "  NO MAP"), (x + 40, y - 8), 0, .5, (255, 255, 255), 1, cv2.LINE_AA)
    cv2.imwrite(path, im)


# ------------------------------------------------------------------- command --
def missing_courses():
    """Courses golfers asked the live server for that have numbered lines but not every map."""
    top = requests.get(LIVE + "/v1/stats", headers=UA, timeout=60).json()["top_courses"]
    return [c["id"] for c in top if c["hole_src"] == "numbered" and c["maps"] < c["holes"] and c["holes"] >= 9]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("ids", nargs="*", help="way/<id> or relation/<id>")
    ap.add_argument("--missing", action="store_true")
    ap.add_argument("--approve", action="store_true", help="copy the drafts of these courses into server/drawn/")
    ap.add_argument("--ponds", default="", help="numbers of suggested ponds to include, e.g. 1,3 (one course)")
    ap.add_argument("--pars", default="", help="pars from the scorecard, e.g. 9:5,18:5 (one course)")
    ap.add_argument("--skip", default="", help="holes to leave alone, e.g. 4,7 (one course)")
    ap.add_argument("--plain", default="", help="holes where the photo misleads: use a plain strip, e.g. 7 (one course)")
    a = ap.parse_args()
    ids = list(dict.fromkeys(a.ids + (missing_courses() if a.missing else [])))
    if not ids or (len(ids) > 1 and (a.ponds or a.pars or a.skip or a.plain)):
        ap.error("name a course, or use --missing; --ponds, --pars, --skip and --plain need exactly one course")
    if a.approve:
        for i in ids:
            name = i.replace("/", "_")
            with open(os.path.join(DRAFTS, name, "draft.json"), encoding="utf-8") as f:
                text = f.read()
            json.loads(text)
            with open(os.path.join(drawn.FOLDER, name + ".json"), "w", encoding="utf-8") as f:
                f.write(text)
            print("approved", i, "- run the server tests before pushing")
        return
    nums = lambda t: [int(v) for v in t.split(",") if v]
    pars = {int(k): int(v) for k, v in (p.split(":") for p in a.pars.split(",") if p)}
    for i in ids:
        try:
            r = draft(i, ponds=nums(a.ponds), pars=pars, skip=nums(a.skip), plain=nums(a.plain))
            print(f"{i} {r['name']}: maps {r['maps_before']} -> {r['maps_after']} of {r['holes']}, "
                  f"{r['photos']} photos, {r['ponds_suggested']} possible ponds, {len(r['doubts'])} doubts")
            for d in r["doubts"]:
                print("    ", d)
        except (LookupError, requests.RequestException) as e:
            print(f"{i}: not possible, {e}")


if __name__ == "__main__":
    main()
