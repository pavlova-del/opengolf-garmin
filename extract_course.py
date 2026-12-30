#!/usr/bin/env python3
"""
extract_course.py - Pull a golf course from OpenStreetMap, report how well it
is mapped, and write a compact per-hole JSON for a Connect IQ rangefinder.

Example (Burns Golf Club Belconnen, Holt ACT):
    pip install requests
    python extract_course.py --name "burns|belconnen|magpies" \
        --bbox -35.232,148.995,-35.215,149.010 --out app/resources/courses/burns.json \
        --maps app/resources/courses/burns --raw burns_raw.json --overrides burns_overrides.json

If the name search misses, the script lists every golf course in the bbox;
re-run with --osm-id way/123456 (or relation/123456).

Data comes from Overpass; if every Overpass server is busy it falls back to the
OSM main API (keep the bbox tight there: it refuses areas over 50k elements).

Output data is OSM-derived: (c) OpenStreetMap contributors, ODbL.
"""
import argparse
import json
import math
import re
import sys
import time
from collections import Counter, defaultdict

import requests

OVERPASS = ["https://overpass-api.de/api/interpreter",
            "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
            "https://overpass.kumi.systems/api/interpreter"]
OSM_API = "https://api.openstreetmap.org/api/0.6/map.json"
HEADERS = {"User-Agent": "OpenGolf-Extractor/3.0"}
GREEN_MATCH_M = 15      # max distance from hole-line end to a green's edge
REVERSE_START_M = 10    # a line starting this close to a green is drawn backwards
REROUTE_MIN_SAVING_M = 100  # walking a reversal must save before we distrust a greenless line
APPROACH_MIN_M = 30     # approach point must be at least this far from green
TEE_STRIP_M = lambda length: min(100, 0.35 * length)  # teeing strip along the hole line


# ---------------------------------------------------------------- Fetching --
def overpass(query):
    last = None
    for attempt, url in enumerate(OVERPASS * 2):
        try:
            r = requests.post(url, data={"data": query}, headers=HEADERS, timeout=120)
            r.raise_for_status()
            return r.json()["elements"]
        except (requests.RequestException, ValueError) as ex:
            last = ex
            print(f"  Overpass {url} failed ({ex.__class__.__name__}); retrying...")
            time.sleep(2 + 3 * attempt)
    raise RuntimeError(f"all Overpass servers failed: {last}")


def osm_api(bbox, timeout_s=20):
    """Download a bbox from the OSM main API, reshaped like Overpass `out geom`."""
    s, w, n, e = bbox
    r = requests.get(OSM_API, params={"bbox": f"{w},{s},{e},{n}"}, headers=HEADERS, timeout=timeout_s)
    r.raise_for_status()
    return with_geometry(r.json()["elements"])


def osm_api_object(osm_type, osm_num, timeout_s=10):
    """One way or relation from the OSM main API, reshaped the same way, or None if it's gone."""
    r = requests.get(OSM_API.replace("/map.json", f"/{osm_type}/{osm_num}/full.json"),
                     headers=HEADERS, timeout=timeout_s)
    if r.status_code in (404, 410):
        return None
    r.raise_for_status()
    return next((x for x in with_geometry(r.json()["elements"])
                 if x["type"] == osm_type and x["id"] == int(osm_num)), None)


def with_geometry(els):
    nodes = {x["id"]: {"lat": x["lat"], "lon": x["lon"]} for x in els if x["type"] == "node"}

    def geom(way):
        return [nodes[i] for i in way["nodes"] if i in nodes]

    def bounds(pts):
        return {"minlat": min(p["lat"] for p in pts), "maxlat": max(p["lat"] for p in pts),
                "minlon": min(p["lon"] for p in pts), "maxlon": max(p["lon"] for p in pts)}

    ways, out = {}, []
    for x in els:
        if x["type"] == "way":
            g = geom(x)
            ways[x["id"]] = g
            if g:
                out.append({"type": "way", "id": x["id"], "tags": x.get("tags", {}),
                            "geometry": g, "bounds": bounds(g)})
    for x in els:
        if x["type"] == "relation":
            members = [{"type": "way", "ref": m["ref"], "role": m["role"], "geometry": ways[m["ref"]]}
                       for m in x["members"] if m["type"] == "way" and ways.get(m["ref"])]
            pts = [p for m in members for p in m["geometry"]]
            if pts:
                out.append({"type": "relation", "id": x["id"], "tags": x.get("tags", {}),
                            "members": members, "bounds": bounds(pts)})
    return out


def pick_course(courses, name_re, osm_id):
    def label(c):
        return f"{c['type']}/{c['id']}: {c.get('tags', {}).get('name', '(unnamed)')}"

    if osm_id:
        typ, _, num = osm_id.partition("/")
        hits = [c for c in courses if c["type"] == typ and str(c["id"]) == num]
    else:
        pat = re.compile(name_re, re.I)
        keys = ("name", "alt_name", "old_name", "official_name", "operator")
        hits = [c for c in courses
                if pat.search(" ".join(c.get("tags", {}).get(k, "") for k in keys))]

    if not hits:
        print("No matching course. Golf courses found in this bbox:")
        for c in courses:
            print("   ", label(c))
        print("Re-run with --osm-id <type>/<id>.")
        sys.exit(1)
    if len(hits) > 1:
        print("Several courses matched; using the first:")
        for c in hits:
            print("   ", label(c))
    return hits[0]


def padded(bounds, pad=0.001):
    return (bounds["minlat"] - pad, bounds["minlon"] - pad,
            bounds["maxlat"] + pad, bounds["maxlon"] + pad)


def is_feature(el):
    t = el.get("tags", {})
    return "golf" in t or (el["type"] == "way" and t.get("natural") == "water")


def load(bbox, name_re, osm_id):
    """Return (course, features), from Overpass or else the OSM main API."""
    s, w, n, e = bbox
    try:
        courses = overpass(f"""[out:json][timeout:60];
(way["leisure"="golf_course"]({s},{w},{n},{e});
 relation["leisure"="golf_course"]({s},{w},{n},{e}););
out tags bb;""")
        course = pick_course(courses, name_re, osm_id)
        s, w, n, e = padded(course["bounds"])
        feats = overpass(f"""[out:json][timeout:90];
(way["golf"]({s},{w},{n},{e});
 relation["golf"]({s},{w},{n},{e});
 way["natural"="water"]({s},{w},{n},{e}););
out geom;""")
        return course, feats
    except RuntimeError as ex:
        print(f"  {ex}\n  Falling back to the OSM main API for bbox {bbox}")
    els = osm_api(bbox)
    course = pick_course([x for x in els if x.get("tags", {}).get("leisure") == "golf_course"],
                         name_re, osm_id)
    s, w, n, e = padded(course["bounds"])
    feats = [x for x in els if is_feature(x) and x["bounds"]["maxlat"] >= s and x["bounds"]["minlat"] <= n
             and x["bounds"]["maxlon"] >= w and x["bounds"]["minlon"] <= e]
    return course, feats


def rings_ll(el):
    """Return a list of (lat, lon) rings/lines for a way or multipolygon."""
    if el["type"] == "way":
        return [[(p["lat"], p["lon"]) for p in el.get("geometry", []) if p]]
    return [[(p["lat"], p["lon"]) for p in m["geometry"] if p]
            for m in el.get("members", [])
            if m.get("role") == "outer" and m.get("geometry")]


# ---------------------------------------------------------------- Geometry --
class Proj:
    """Local equirectangular projection in metres; fine at course scale."""
    R = 6371008.8

    def __init__(self, lat0, lon0):
        self.lat0, self.lon0 = lat0, lon0
        self.k = math.cos(math.radians(lat0))

    def fwd(self, lat, lon):
        return (math.radians(lon - self.lon0) * self.k * self.R,
                math.radians(lat - self.lat0) * self.R)

    def inv(self, x, y):
        return (self.lat0 + math.degrees(y / self.R),
                self.lon0 + math.degrees(x / (self.R * self.k)))


def edges(ring):
    return zip(ring, ring[1:] + ring[:1])


def signed_area(ring):
    return sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in edges(ring)) / 2


def centroid(ring):
    a = signed_area(ring)
    if abs(a) < 1e-6:
        return (sum(p[0] for p in ring) / len(ring), sum(p[1] for p in ring) / len(ring))
    cx = sum((x1 + x2) * (x1 * y2 - x2 * y1) for (x1, y1), (x2, y2) in edges(ring))
    cy = sum((y1 + y2) * (x1 * y2 - x2 * y1) for (x1, y1), (x2, y2) in edges(ring))
    return (cx / (6 * a), cy / (6 * a))


def bbox_of(pts):
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs), min(ys), max(xs), max(ys))


def bbox_dist_sq(b1, b2):
    dx = 0.0
    if b1[2] < b2[0]:
        dx = b2[0] - b1[2]
    elif b2[2] < b1[0]:
        dx = b1[0] - b2[2]
    dy = 0.0
    if b1[3] < b2[1]:
        dy = b2[1] - b1[3]
    elif b2[3] < b1[1]:
        dy = b1[1] - b2[3]
    return dx * dx + dy * dy


def point_bbox_dist_sq(px, py, box):
    dx = 0.0
    if px < box[0]:
        dx = box[0] - px
    elif px > box[2]:
        dx = px - box[2]
    dy = 0.0
    if py < box[1]:
        dy = box[1] - py
    elif py > box[3]:
        dy = py - box[3]
    return dx * dx + dy * dy


def inside(p, ring):
    x, y = p[0], p[1]
    res = False
    x1, y1 = ring[-1]
    for x2, y2 in ring:
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            res = not res
        x1, y1 = x2, y2
    return res


def ray_hits(o, d, ring):
    """Parameters t where the ray o + t*d crosses the ring's edges."""
    ts = []
    for (x1, y1), (x2, y2) in edges(ring):
        ex, ey = x2 - x1, y2 - y1
        den = d[0] * ey - d[1] * ex
        if abs(den) < 1e-12:
            continue
        t = ((x1 - o[0]) * ey - (y1 - o[1]) * ex) / den
        u = ((x1 - o[0]) * d[1] - (y1 - o[1]) * d[0]) / den
        if 0 <= u <= 1:
            ts.append(t)
    return ts


def front_back(approach, mid, rings):
    dx, dy = mid[0] - approach[0], mid[1] - approach[1]
    length = math.hypot(dx, dy)
    if length < 1:
        return None, None
    d = (dx / length, dy / length)
    ts = [t for r in rings for t in ray_hits(approach, d, r) if t > 0]
    if len(ts) < 2:  # approach inside green or odd shape: project vertices
        ts = [(x - approach[0]) * d[0] + (y - approach[1]) * d[1] for r in rings for x, y in r]
    tf, tb = min(ts), max(ts)
    pt = lambda t: (approach[0] + d[0] * t, approach[1] + d[1] * t)
    return pt(tf), pt(tb)


def dist(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def edge_dist(p, ring):
    """Distance from p to the nearest point on the ring's boundary."""
    px, py = p[0], p[1]
    best2 = math.inf
    x1, y1 = ring[-1]
    for x2, y2 in ring:
        ex, ey = x2 - x1, y2 - y1
        l2 = ex * ex + ey * ey
        if l2 == 0.0:
            dx, dy = px - x1, py - y1
        else:
            t = ((px - x1) * ex + (py - y1) * ey) / l2
            if t <= 0.0:
                dx, dy = px - x1, py - y1
            elif t >= 1.0:
                dx, dy = px - x2, py - y2
            else:
                dx, dy = px - (x1 + t * ex), py - (y1 + t * ey)
        d2 = dx * dx + dy * dy
        if d2 < best2:
            best2 = d2
        x1, y1 = x2, y2
    return math.sqrt(best2)


def gap(p, rings, rboxes=None):
    """0 if p is inside any ring, else distance to the nearest edge."""
    px, py = p[0], p[1]
    if rboxes is None:
        if any(inside(p, r) for r in rings):
            return 0.0
        return min(edge_dist(p, r) for r in rings)
    best = math.inf
    for r, rb in zip(rings, rboxes):
        if rb[0] <= px <= rb[2] and rb[1] <= py <= rb[3] and inside(p, r):
            return 0.0
        if point_bbox_dist_sq(px, py, rb) < best * best:
            d = edge_dist(p, r)
            if d < best:
                best = d
    return best


# ---------------------------------------------------------------- Hole map --
# Shape codes, in the order the watch draws them.
ROUGH, FAIRWAY, WATER, BUNKER, GREEN, TEE = range(6)
ROUGH_HALF_M = (14, 24) # half-width range of the drawn hole corridor, by hole length
FAIRWAY_NEAR_M = 10     # a fairway within this of the hole line belongs to it
BUNKER_NEAR_M = 30      # bunkers this close to the line or green are in play
WATER_NEAR_M = 40
TEE_NEAR_M = 15         # tee boxes this close to the first part of the line
FIT_RADIUS_PX = 112     # hole fits inside this radius of the 260 px round screen
WIDEN_MAX = 2.2         # sideways exaggeration so long, thin holes fill the screen
WIDEN_PER_M = 1 / 180   # ...scaled by hole length: par 3s stay true to shape
SCREEN_PX = 260
MAP_MAX_PTS = 40        # per polygon, to keep watch drawing and memory cheap
ZOOM_VIEW_M = 220       # approach close-up covers this much of the hole before the green
ZOOM_MIN_HOLE_M = 260   # shorter holes already fit on screen at close-up scale
# Half-size of a title / number / club label on the FR255: lines are XTINY 19 px,
# MEDIUM 37 px, XTINY 19 px tall; widest text "TARGET" 53 px / "999+" 60 px
# (measured in the SDK), plus a little margin.
LABEL_HALF_PX = (34, 40)


def place_labels(shapes):
    """Screen positions for the left and right distance labels that cover as
    little of the drawing as possible, preferring mid-height and level pairs."""
    poly_boxes = []
    for s in shapes:
        p = [(s[1 + 2 * j], s[2 + 2 * j]) for j in range(len(s) // 2)]
        poly_boxes.append((p, bbox_of(p)))
    c, r, (hw, hh) = SCREEN_PX / 2, SCREEN_PX / 2 - 4, LABEL_HALF_PX

    def spot(side, y):
        dy = max(abs(y - hh - c), abs(y + hh - c))
        if dy >= r:
            return None
        x = c + side * (math.sqrt(r * r - dy * dy) - hw)
        x0, x1 = int(x - hw), int(x + hw)
        y0, y1 = int(y - hh), int(y + hh)
        active = [
            (p, bx0, by0, bx1, by1)
            for p, (bx0, by0, bx1, by1) in poly_boxes
            if bx1 >= x0 and bx0 <= x1 and by1 >= y0 and by0 <= y1
        ]
        if not active:
            return round(x), 0
        covered = 0
        for sx in range(x0, x1 + 1, 3):
            for sy in range(y0, y1 + 1, 3):
                for p, bx0, by0, bx1, by1 in active:
                    if bx0 <= sx <= bx1 and by0 <= sy <= by1 and inside((sx, sy), p):
                        covered += 1
                        break
        return round(x), covered

    ys = range(60, 201, 6)
    left = {y: spot(-1, y) for y in ys}
    right = {y: spot(1, y) for y in ys}
    candidates = [(left[a][1] + right[b][1] + 0.05 * (abs(a - c) + abs(b - c)) + 0.1 * abs(a - b), a, b)
                  for a in ys for b in ys if left[a] and right[b]]
    if not candidates:
        return [45, 130, 215, 130]
    _, a, b = min(candidates)
    return [left[a][0], a, right[b][0], b]


def simplify(pts, tol):
    """Douglas-Peucker."""
    if len(pts) < 3:
        return pts
    (x1, y1), (x2, y2) = pts[0], pts[-1]
    dx, dy = x2 - x1, y2 - y1
    norm = math.hypot(dx, dy)
    far, idx = -1.0, 0
    for i, (x, y) in enumerate(pts[1:-1], 1):
        d = abs(dy * (x - x1) - dx * (y - y1)) / norm if norm else math.hypot(x - x1, y - y1)
        if d > far:
            far, idx = d, i
    if far <= tol:
        return [pts[0], pts[-1]]
    return simplify(pts[:idx + 1], tol)[:-1] + simplify(pts[idx:], tol)


def simplify_ring(ring, tol):
    return simplify(ring + ring[:1], tol)[:-1]


def chaikin(ring, iterations=2):
    """Corner-cutting smoothing of a closed ring."""
    for _ in range(iterations):
        out = []
        for (x1, y1), (x2, y2) in edges(ring):
            out += [(0.75 * x1 + 0.25 * x2, 0.75 * y1 + 0.25 * y2), (0.25 * x1 + 0.75 * x2, 0.25 * y1 + 0.75 * y2)]
        ring = out
    return ring


def clip(ring, xmin, ymin, xmax, ymax):
    """Sutherland-Hodgman clip of a polygon to a rectangle."""
    def cut(pts, inside_fn, cross):
        out = []
        for a, b in zip(pts, pts[1:] + pts[:1]):
            if inside_fn(b):
                if not inside_fn(a):
                    out.append(cross(a, b))
                out.append(b)
            elif inside_fn(a):
                out.append(cross(a, b))
        return out

    def at_x(x):
        return lambda a, b: (x, a[1] + (b[1] - a[1]) * (x - a[0]) / (b[0] - a[0]))

    def at_y(y):
        return lambda a, b: (a[0] + (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1]), y)

    for inside_fn, cross in ((lambda p: p[0] >= xmin, at_x(xmin)), (lambda p: p[0] <= xmax, at_x(xmax)),
                             (lambda p: p[1] >= ymin, at_y(ymin)), (lambda p: p[1] <= ymax, at_y(ymax))):
        ring = cut(ring, inside_fn, cross)
        if not ring:
            break
    return ring


def sub_line(line, a, b):
    """The part of a polyline between arc lengths a and b."""
    out, s = [], 0.0
    for p, q in zip(line, line[1:]):
        seg = dist(p, q)
        for t in (a, b):
            if s <= t <= s + seg and seg > 0:
                f = (t - s) / seg
                out.append((p[0] + (q[0] - p[0]) * f, p[1] + (q[1] - p[1]) * f))
        if a < s + seg and s + seg < b:
            out.append(q)
        s += seg
    out.sort(key=lambda p: along(line, p))
    return out


def along(line, p):
    """Arc length of the point on the polyline nearest to p."""
    best, s, acc = math.inf, 0.0, 0.0
    for a, b in zip(line, line[1:]):
        ex, ey = b[0] - a[0], b[1] - a[1]
        l2 = ex * ex + ey * ey
        t = 0 if l2 == 0 else max(0, min(1, ((p[0] - a[0]) * ex + (p[1] - a[1]) * ey) / l2))
        d = dist(p, (a[0] + t * ex, a[1] + t * ey))
        if d < best:
            best, s = d, acc + t * math.sqrt(l2)
        acc += math.sqrt(l2)
    return s


def buffer_line(line, half, back=0.0, ahead=0.0):
    """Rounded 'sausage' polygon around a polyline, extended back and ahead."""
    def unit(a, b):
        l = dist(a, b) or 1.0
        return (b[0] - a[0]) / l, (b[1] - a[1]) / l

    d0, d1 = unit(line[0], line[1]), unit(line[-2], line[-1])
    pts = [(line[0][0] - d0[0] * back, line[0][1] - d0[1] * back)] + line[1:-1] + \
          [(line[-1][0] + d1[0] * ahead, line[-1][1] + d1[1] * ahead)]
    left, right = [], []
    for i, p in enumerate(pts):
        ds = [unit(pts[j], pts[j + 1]) for j in (i - 1, i) if 0 <= j < len(pts) - 1]
        ns = [(-d[1], d[0]) for d in ds]
        nx, ny = sum(n[0] for n in ns), sum(n[1] for n in ns)
        l = math.hypot(nx, ny) or 1.0
        nx, ny = nx / l, ny / l
        scale = half / max(0.5, nx * ns[0][0] + ny * ns[0][1])
        left.append((p[0] + nx * scale, p[1] + ny * scale))
        right.append((p[0] - nx * scale, p[1] - ny * scale))

    def cap(p, d, sign):
        n = (-d[1], d[0])
        return [(p[0] + sign * half * (n[0] * math.cos(a) + d[0] * math.sin(a)),
                 p[1] + sign * half * (n[1] * math.cos(a) + d[1] * math.sin(a)))
                for a in (math.pi * k / 6 for k in range(1, 6))]

    return left + cap(pts[-1], d1, 1) + right[::-1] + cap(pts[0], d0, -1)


def ring_dist(ring, samples, rbox=None, limit=math.inf):
    """0 if any sample point lies inside the ring, else the nearest gap (or > limit if farther)."""
    if rbox is None:
        rbox = bbox_of(ring)
    bx0, by0, bx1, by1 = rbox
    best = math.inf
    cap = limit
    for s in samples:
        sx, sy = s[0], s[1]
        if bx0 <= sx <= bx1 and by0 <= sy <= by1 and inside(s, ring):
            return 0.0
        lim = best if best < cap else cap
        if point_bbox_dist_sq(sx, sy, rbox) <= lim * lim:
            d = edge_dist(s, ring)
            if d < best:
                best = d
    return best


def hole_maps(played, kinds, ll6):
    """One clean diagram per hole. `played` is [(rec, line, green)] with lines
    tee -> green; `kinds` maps FAIRWAY/WATER/BUNKER/TEE to lists of rings, and
    "drawn" to [(hole number, fairway ring)].

    Local frame: metres, origin at the tee, +y towards the green middle, +x to
    the right. Shapes are pre-projected to screen pixels; the watch gets the
    scales `k` ([sideways, lengthways] px per metre x1000) and centre `c` to
    place GPS positions. Longer holes are drawn up to WIDEN_MAX times wider
    than true scale."""
    info = []
    for rec, line, green in played:
        samples = [line[0]]
        total = sum(dist(a, b) for a, b in zip(line, line[1:]))
        s = 5.0
        while s < total:
            samples.append(sub_line(line, s, s)[0])
            s += 5.0
        samples.append(line[-1])
        tee_samples = samples[:max(2, int(len(samples) * 0.45))]
        g_boxes = [bbox_of(gr) for gr in green["rings"]]
        g_union = (
            min(b[0] for b in g_boxes), min(b[1] for b in g_boxes),
            max(b[2] for b in g_boxes), max(b[3] for b in g_boxes),
        )
        info.append({
            "rec": rec, "line": line, "green": green, "len": total,
            "samples": samples, "sbox": bbox_of(samples),
            "tee_samples": tee_samples, "tbox": bbox_of(tee_samples),
            "gboxes": g_boxes, "gunion": g_union,
        })

    def near(ring, rbox, h, best):
        d = math.inf
        cap = best
        if bbox_dist_sq(rbox, h["sbox"]) <= cap * cap:
            d = ring_dist(ring, h["samples"], rbox, cap)
            if d < cap:
                cap = d
        if d > 0.0 and bbox_dist_sq(rbox, h["gunion"]) <= cap * cap:
            grings, gboxes = h["green"]["rings"], h["gboxes"]
            for p in ring:
                if point_bbox_dist_sq(p[0], p[1], h["gunion"]) <= cap * cap:
                    gd = gap(p, grings, gboxes)
                    if gd < d:
                        d = gd
                        if d < cap:
                            cap = d
                        if d == 0.0:
                            return 0.0
        return d

    def owner(ring, rbox, box_key, measure, limit):
        best_d = math.inf
        best_i = None
        for i, h in enumerate(info):
            cap = best_d if best_d < limit else limit
            if box_key is not None and bbox_dist_sq(rbox, h[box_key]) > cap * cap:
                continue
            d = measure(ring, rbox, h, cap)
            if d < best_d:
                best_d = d
                best_i = i
        return best_i if best_d <= limit else None

    assigned = defaultdict(list)
    for n, ring in kinds.get("drawn", ()):
        for i in (i for i, h in enumerate(info) if h["rec"]["n"] == n):
            assigned[i].append((FAIRWAY, ring))
    for ring in kinds[FAIRWAY]:
        rbox = bbox_of(ring)
        i = owner(ring, rbox, "sbox", lambda r, rb, h, lim: ring_dist(r, h["samples"], rb, lim), FAIRWAY_NEAR_M)
        if i is not None:
            assigned[i].append((FAIRWAY, ring))
    for ring in kinds[BUNKER]:
        rbox = bbox_of(ring)
        i = owner(ring, rbox, None, near, BUNKER_NEAR_M)
        if i is not None:
            assigned[i].append((BUNKER, ring))
    for ring in kinds[TEE]:
        rbox = bbox_of(ring)
        i = owner(ring, rbox, "tbox", lambda r, rb, h, lim: ring_dist(r, h["tee_samples"], rb, lim), TEE_NEAR_M)
        if i is not None:
            assigned[i].append((TEE, ring))
    w_lim2 = WATER_NEAR_M * WATER_NEAR_M
    for ring in kinds[WATER]:
        rbox = bbox_of(ring)
        for i, h in enumerate(info):
            if bbox_dist_sq(rbox, h["sbox"]) <= w_lim2 and ring_dist(ring, h["samples"], rbox, WATER_NEAR_M) <= WATER_NEAR_M:
                assigned[i].append((WATER, ring))

    for i, h in enumerate(info):
        rec, line, green = h["rec"], h["line"], h["green"]
        o = line[0]
        ux, uy = green["mid"][0] - o[0], green["mid"][1] - o[1]
        norm = math.hypot(ux, uy)
        if norm < 1.0:
            continue
        ux, uy = ux / norm, uy / norm
        local = lambda p: ((p[0] - o[0]) * uy - (p[1] - o[1]) * ux, (p[0] - o[0]) * ux + (p[1] - o[1]) * uy)

        rough_half = min(ROUGH_HALF_M[1], max(ROUGH_HALF_M[0], h["len"] * 0.12))
        widen = min(WIDEN_MAX, max(1.0, h["len"] * WIDEN_PER_M))
        shapes = [(ROUGH, buffer_line(line, rough_half, back=8, ahead=12))]
        shapes += [(GREEN, r) for r in green["rings"]]
        shapes += assigned[i]
        if (rec["par"] or 4) >= 4 and not any(k == FAIRWAY for k, _ in assigned[i]):
            # No fairway mapped: infer one from the landing zone to short of the green.
            start, end = h["len"] * 0.4, h["len"] - 30
            if end - start > 40:
                shapes.append((FAIRWAY, buffer_line(sub_line(line, start, end), 14)))
                rec["fairway_inferred"] = True

        shapes = [(k, [local(p) for p in r]) for k, r in shapes]
        views = [render_view(shapes, [p for k, r in shapes if k != WATER for p in r], widen, 0.0)]
        if h["len"] > ZOOM_MIN_HOLE_M:
            # Approach close-up: the last ZOOM_VIEW_M of the hole plus the green.
            s0 = h["len"] - ZOOM_VIEW_M
            corridor = buffer_line(sub_line(line, s0, h["len"]), rough_half, ahead=12)
            frame = [local(p) for p in corridor] + [local(p) for r in green["rings"] for p in r]
            zoom_widen = min(WIDEN_MAX, max(1.0, ZOOM_VIEW_M * WIDEN_PER_M))
            views.append(render_view(shapes, frame, zoom_widen, s0))

        rec["map"] = {"o": ll6(o), "u": [round(ux * 1e4), round(uy * 1e4)],
                      "line": [round(c) for p in line for c in local(p)],
                      "m": [round(c) for c in local(green["mid"])],
                      "views": views}


def render_view(shapes, frame, widen, s0):
    """Fit `frame` (local metres) to the round screen and project `shapes` into
    pixels. `s0` is how far along the hole line the view starts (0 = whole hole)."""
    xmin, xmax = min(p[0] for p in frame), max(p[0] for p in frame)
    ymin, ymax = min(p[1] for p in frame), max(p[1] for p in frame)
    cx, cy = (xmin + xmax) / 2, (ymin + ymax) / 2
    max_r = max((math.hypot((p[0] - cx) * widen, p[1] - cy) for p in frame), default=1.0)
    ky = FIT_RADIUS_PX / max(max_r, 1.0)
    kx = ky * widen
    hx, hy = SCREEN_PX / 2 / kx, SCREEN_PX / 2 / ky
    screen = lambda p: (SCREEN_PX / 2 + (p[0] - cx) * kx, SCREEN_PX / 2 - (p[1] - cy) * ky)

    out = []
    for kind, ring in shapes:
        ring = clip(ring, cx - hx, cy - hy, cx + hx, cy + hy)
        if len(ring) < 3:
            continue
        px = [screen(p) for p in ring]
        if kind in (BUNKER, TEE):
            # Keep small features visible: at least 7 px across.
            xs, ys = [p[0] for p in px], [p[1] for p in px]
            size = max(max(xs) - min(xs), max(ys) - min(ys))
            if size < 7:
                mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
                f = 7 / max(size, 0.1)
                px = [(mx + (x - mx) * f, my + (y - my) * f) for x, y in px]
        px = simplify_ring(px, 0.6)
        if kind in (ROUGH, FAIRWAY, GREEN, BUNKER, WATER):
            px = chaikin(px, 2)
        tol = 0.4
        simple = simplify_ring(px, tol)
        while len(simple) > MAP_MAX_PTS:
            tol *= 1.5
            simple = simplify_ring(px, tol)
        flat = []
        for x, y in simple:
            p = [round(x), round(y)]
            if flat[-2:] != p:
                flat += p
        if len(flat) >= 6:
            out.append([kind] + flat)
    out.sort(key=lambda s: s[0])
    return {"s0": round(s0), "k": [round(kx * 1000), round(ky * 1000)], "c": [round(cx), round(cy)],
            "lab": place_labels(out), "shapes": out}


# -------------------------------------------------------------------- Main --
def _boundary_polygons(course, proj):
    """Parse optional GeoJSON Polygon/MultiPolygon boundary into projected [(outer, holes, box)]."""
    geom = course.get("boundary")
    if not isinstance(geom, dict):
        return []
    gtype = geom.get("type")
    coords = geom.get("coordinates") or []
    raw_polys = [coords] if gtype == "Polygon" else (coords if gtype == "MultiPolygon" else [])
    out = []
    for poly in raw_polys:
        if not poly or len(poly[0]) < 3:
            continue
        outer = [proj.fwd(lat, lon) for lon, lat in poly[0]]
        holes = [[proj.fwd(lat, lon) for lon, lat in r] for r in poly[1:] if len(r) >= 3]
        out.append((outer, holes, bbox_of(outer)))
    return out


def _point_in_boundary(p, bpolys) -> bool:
    px, py = p[0], p[1]
    for outer, holes, (x0, y0, x1, y1) in bpolys:
        if x0 <= px <= x1 and y0 <= py <= y1 and inside(p, outer):
            if not any(inside(p, hr) for hr in holes):
                return True
    return False


def _line_in_boundary(line, bpolys) -> bool:
    """True when at least half of a hole line's vertices or its midpoint lie inside the course polygon."""
    if not bpolys:
        return True
    in_verts = sum(1 for p in line if _point_in_boundary(p, bpolys))
    if in_verts * 2 >= len(line):
        return True
    total = sum(dist(a, c) for a, c in zip(line, line[1:]))
    if total > 0.0:
        mid = sub_line(line, total * 0.5, total * 0.5)[0]
        if _point_in_boundary(mid, bpolys):
            return True
    return False


def backwards_by_routing(lines, trusted):
    """Hole numbers whose lines look drawn green -> tee, judged by the walk
    between holes: each tee is normally close to the previous green.

    `lines` maps hole number -> line and `trusted` holds the numbers whose
    direction is already known. A line is only called backwards if reversing
    it saves at least REROUTE_MIN_SAVING_M of walking."""
    out = set()
    run = []

    def solve():
        # Cheapest walk through the run, with each hole as drawn (0) or reversed (1).
        best = {0: (0.0, ()), 1: (REROUTE_MIN_SAVING_M, (run[0],))}
        if run[0] in trusted:
            del best[1]
        for prev, n in zip(run, run[1:]):
            a, b = lines[prev], lines[n]
            step = {}
            for rev in ((0,) if n in trusted else (0, 1)):
                tee = b[-1] if rev else b[0]
                cost, flips = min((c + dist(a[0] if r else a[-1], tee), f) for r, (c, f) in best.items())
                step[rev] = (cost + REROUTE_MIN_SAVING_M, flips + (n,)) if rev else (cost, flips)
            best = step
        out.update(min(best.values())[1])

    for n in sorted(lines):
        if run and n != run[-1] + 1:
            solve()
            run = []
        run.append(n)
    if run:
        solve()
    return out


def build(course, feats):
    b = course["bounds"]
    P = Proj((b["minlat"] + b["maxlat"]) / 2, (b["minlon"] + b["maxlon"]) / 2)
    xy = lambda ring: [P.fwd(*ll) for ll in ring]
    # Integer microdegrees: Monkey C parses JSON decimals as 32-bit floats (~1 m error).
    ll6 = lambda p: [round(v * 1e6) for v in P.inv(*p)]

    bpolys = _boundary_polygons(course, P)
    counts = Counter(f["tags"].get("golf") or "water(natural)" for f in feats if "estimated" not in f["tags"])

    def polys(kind):
        out = []
        for f in (f for f in feats if f["tags"].get("golf") == kind):
            rings = [xy(r) for r in rings_ll(f) if len(r) >= 3]
            if rings:
                biggest = max(rings, key=lambda r: abs(signed_area(r)))
                out.append({"id": f["id"], "ref": f["tags"].get("ref", ""), "rings": rings, "mid": centroid(biggest),
                            "estimated": "estimated" in f["tags"]})
        return out

    greens, tees = polys("green"), polys("tee")
    water = [xy(r) for f in feats
             if f["tags"].get("golf") in ("water_hazard", "lateral_water_hazard") or "golf" not in f["tags"]
             for r in rings_ll(f) if len(r) >= 3]
    fairways = polys("fairway")
    # A drawn fairway says whose it is; a mapped one goes to the nearest hole line.
    drawn_fairways = [(int(f["ref"]), r) for f in fairways if f["estimated"] and f["ref"] for r in f["rings"]]
    kinds = {FAIRWAY: [r for f in fairways if not (f["estimated"] and f["ref"]) for r in f["rings"]], WATER: water,
             "drawn": drawn_fairways,
             BUNKER: [r for f in polys("bunker") for r in f["rings"]], TEE: [r for f in tees for r in f["rings"]]}
    played = []

    def nearest_green(p):
        best = min(((gap(p, g["rings"]), g) for g in greens), key=lambda x: x[0], default=None)
        return best if best and best[0] <= GREEN_MATCH_M else None

    def on_tee(p):
        return any(inside(p, r) for tee in tees for r in tee["rings"])

    def drawn_backwards(line):
        """True/False when mapped greens or tees settle it, None when they don't."""
        if nearest_green(line[-1]):
            return False
        start = nearest_green(line[0])
        if start and start[0] <= REVERSE_START_M:
            return True
        tee_first, tee_last = on_tee(line[0]), on_tee(line[-1])
        return tee_last if tee_first != tee_last else None

    def add_hole_line(n, par, hcp, line, backwards=None):
        length = sum(dist(a, c) for a, c in zip(line, line[1:]))
        # Some mappers draw holes green -> tee; the line must run tee -> green.
        if drawn_backwards(line) if backwards is None else backwards:
            line = line[::-1]
            flipped.append(n)
        match = nearest_green(line[-1])

        end = line[-1]
        rec = {"n": n, "par": par, "hcp": hcp, "len": round(length), "tee": ll6(line[0])}
        # Far end of the teeing strip: forward tees sit along the start of the hole
        # line, well ahead of the back tee the line starts from.
        rec["tee2"] = ll6(sub_line(line, TEE_STRIP_M(length), TEE_STRIP_M(length))[0])
        if match:
            g = match[1]
            claims[g["id"]].append(n)
            approach = next((p for p in reversed(line[:-1])
                             if dist(p, end) >= APPROACH_MIN_M
                             and not any(inside(p, r) for r in g["rings"])), line[0])
            # An estimated green is only a circle, so its edges mean nothing.
            f_pt, b_pt = (None, None) if g["estimated"] else front_back(approach, g["mid"], g["rings"])
            rec["m"] = ll6(g["mid"])
            if f_pt:
                rec["f"], rec["b"] = ll6(f_pt), ll6(b_pt)
            played.append((rec, line, g))
        else:
            # No green mapped here, but hole lines end on the green by OSM convention.
            # That is good enough for a middle distance, not for a front or back.
            rec["m"] = ll6(end)
        holes.append(rec)
        report.append((n, par, hcp, round(length), match[0] if match else None,
                       (dist(f_pt, b_pt) if "f" in rec else None)))

    holes, report, unnumbered, flipped = [], [], 0, []
    claims = defaultdict(list)
    numbered_ways = []
    unnumbered_ways = []
    for h in (f for f in feats if f["type"] == "way" and f["tags"].get("golf") == "hole"):
        t = h["tags"]
        m = re.match(r"\d+", t.get("ref", ""))
        line = xy(rings_ll(h)[0])
        if len(line) < 2:
            continue
        par = int(t["par"]) if t.get("par", "").isdigit() else None
        hcp = int(t["handicap"]) if t.get("handicap", "").isdigit() else None
        if not m:
            unnumbered += 1
            unnumbered_ways.append((par, hcp, line))
            continue
        numbered_ways.append((int(m.group()), par, hcp, line))

    # Exclude leaked holes from adjacent neighboring courses when the course boundary polygon is available.
    if bpolys:
        inside_numbered = [w for w in numbered_ways if _line_in_boundary(w[3], bpolys)]
        if inside_numbered:
            numbered_ways = inside_numbered
        inside_unnumbered = [w for w in unnumbered_ways if _line_in_boundary(w[2], bpolys)]
        if inside_unnumbered:
            unnumbered_ways = inside_unnumbered

    # Without greens or tees to go by, use the routing to spot lines drawn backwards.
    # Repeated numbers (27-hole clubs) have no single route, so leave those as drawn.
    ref_counts = Counter(w[0] for w in numbered_ways)
    route, known = {}, {}
    for n, _, _, line in numbered_ways:
        if ref_counts[n] == 1:
            backwards = drawn_backwards(line)
            route[n] = line[::-1] if backwards else line
            if backwards is not None:
                known[n] = backwards
    rerouted = backwards_by_routing(route, known)
    for n, par, hcp, line in numbered_ways:
        add_hole_line(n, par, hcp, line, True if n in rerouted else known.get(n))

    # Fallback 1: course has golf=hole ways but mapper omitted ref numbers.
    if not holes and unnumbered_ways:
        for idx, (par, hcp, line) in enumerate(unnumbered_ways[:27], 1):
            add_hole_line(idx, par, hcp, line)

    # Fallback 2: course has golf=green polygons (and optional fairways/tees)
    # mapped on OSM or AI-extracted, without golf=hole centerline ways.
    if not holes and greens:
        synth_greens = greens
        if bpolys:
            inside_greens = [g for g in greens if _point_in_boundary(g["mid"], bpolys)]
            if inside_greens:
                synth_greens = inside_greens
        fairway_polys = polys("fairway")
        tee_clusters = []
        for t in tees:
            for cl in tee_clusters:
                if any(dist(t["mid"], o["mid"]) < 45.0 for o in cl):
                    cl.append(t)
                    break
            else:
                tee_clusters.append([t])

        def green_sort_key(g):
            m = re.match(r"\d+", str(g.get("ref", "")))
            return (0, int(m.group())) if m else (1, g["id"])

        ordered_greens = sorted(synth_greens, key=green_sort_key)[:27]
        used_tees = set()
        used_fws = set()
        synth_lines = {}

        # Pass A: match greens with an adjacent fairway corridor first (par 4 / par 5).
        for idx, g in enumerate(ordered_greens, 1):
            gm = g["mid"]
            fw_cands = []
            for fi, fw in enumerate(fairway_polys):
                if fi in used_fws:
                    continue
                d_fg = ring_dist(fw["rings"][0], g["rings"][0])
                if d_fg <= 75.0:
                    fw_cands.append((d_fg, fi, fw))
            if not fw_cands:
                continue
            _, fi, fw = min(fw_cands, key=lambda x: x[0])
            used_fws.add(fi)
            far_pt = max(fw["rings"][0], key=lambda p: dist(p, gm))
            fw_mid = fw["mid"]
            fw_d = dist(fw_mid, gm)
            # Direction from green -> far end of fairway; prefer tees aligned beyond the fairway.
            vx, vy = far_pt[0] - gm[0], far_pt[1] - gm[1]
            vnorm = math.hypot(vx, vy)
            best_t = (math.inf, -1, None)
            for ti, cl in enumerate(tee_clusters):
                if ti in used_tees:
                    continue
                d_far = min(dist(t["mid"], far_pt) for t in cl)
                if d_far > 140.0:
                    continue
                bt = max(cl, key=lambda t: dist(t["mid"], gm))["mid"]
                d_gm = dist(bt, gm)
                if d_gm <= max(fw_d, 100.0):
                    continue
                # Check alignment along fairway axis (avoid lateral neighbor tees)
                if vnorm > 1.0:
                    cos_a = ((bt[0] - gm[0]) * vx + (bt[1] - gm[1]) * vy) / (d_gm * vnorm)
                    if cos_a < 0.45:
                        continue
                if d_far < best_t[0]:
                    best_t = (d_far, ti, bt)
            if best_t[2] is not None:
                used_tees.add(best_t[1])
                back_tee = best_t[2]
            else:
                back_tee = far_pt
            if dist(back_tee, gm) >= 85.0:
                synth_lines[idx] = [back_tee, fw_mid, gm]

        # Pass B: remaining greens (par 3s or courses with sparse fairways) paired to unused tee clusters.
        for idx, g in enumerate(ordered_greens, 1):
            if idx in synth_lines:
                continue
            gm = g["mid"]
            cand = []
            for ti, cl in enumerate(tee_clusters):
                if ti in used_tees:
                    continue
                bt = max(cl, key=lambda t: dist(t["mid"], gm))["mid"]
                d = dist(bt, gm)
                if not (90.0 <= d <= 360.0):
                    continue
                # Don't steal a tee sitting directly on another hole's green edge (< 28m) if a cleaner one exists
                near_other = min(
                    (dist(bt, og["mid"]) for og in ordered_greens if og["id"] != g["id"]),
                    default=math.inf,
                )
                penalty = 60.0 if near_other < 28.0 else 0.0
                cand.append((d + penalty, ti, bt))
            if cand:
                _, ti, bt = min(cand, key=lambda x: x[0])
                used_tees.add(ti)
                synth_lines[idx] = [bt, gm]
            else:
                synth_lines[idx] = [(gm[0], gm[1] - 150.0), gm]

        for idx in range(1, len(ordered_greens) + 1):
            add_hole_line(idx, None, None, synth_lines[idx])

    hole_maps(played, kinds, ll6)
    holes.sort(key=lambda r: r["n"])
    report.sort(key=lambda r: r[0])
    shared = sorted(sorted(v) for v in claims.values() if len(v) > 1)
    return holes, report, counts, unnumbered, sorted(flipped), shared


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--name", default="burns|belconnen|magpies", help="regex matched against course names")
    ap.add_argument("--bbox", default="-35.232,148.995,-35.215,149.010", help="south,west,north,east")
    ap.add_argument("--osm-id", help="e.g. way/123456 if the name search misses")
    ap.add_argument("--out", default="course.json")
    ap.add_argument("--raw", help="optionally save the raw features here")
    ap.add_argument("--overrides", help='JSON {"src": url, "holes": {"1": {"par": 5, "hcp": 7}}}')
    ap.add_argument("--links", action="store_true", help="print map links to each green middle")
    ap.add_argument("--maps", help="directory for per-hole diagram JSON (hN.json) and maps.xml")
    ap.add_argument("--id", default="Course", help="resource id prefix for the hole diagrams")
    a = ap.parse_args()

    bbox = [float(v) for v in a.bbox.split(",")]
    course, feats = load(bbox, a.name, a.osm_id)
    name = course.get("tags", {}).get("name", "(unnamed)")
    print(f"\nCourse: {name}  [{course['type']}/{course['id']}]")

    if a.raw:
        with open(a.raw, "w") as fh:
            json.dump(feats, fh)

    holes, report, counts, unnumbered, flipped, shared = build(course, feats)

    idx_src = None
    if a.overrides:
        with open(a.overrides) as fh:
            ov = json.load(fh)
        idx_src = ov.get("src")
        by_n = {r["n"]: r for r in holes}
        for k, fields in ov.get("holes", {}).items():
            if int(k) in by_n:
                by_n[int(k)].update({f: fields[f] for f in ("par", "hcp") if f in fields})
        report = [(n, by_n[n]["par"], by_n[n]["hcp"], *rest) for n, _, _, *rest in report]

    print("\nMapped features:")
    for k, v in sorted(counts.items(), key=lambda kv: -kv[1]):
        print(f"  {k:<22}{v}")
    if unnumbered:
        print(f"  (holes without a ref number: {unnumbered})")
    if flipped:
        print(f"  (hole lines drawn green->tee, reversed: {flipped})")

    print("\n Hole  Par  Hcp  Line(m)  Green match     Green depth")
    for n, par, hcp, length, gd, depth in report:
        gm = "none" if gd is None else ("on green" if gd == 0 else f"{gd:.0f} m away")
        dp = "-" if depth is None else f"{depth:.0f} m"
        print(f" {n:>4}  {par or '-':>3}  {hcp or '-':>3}  {length:>7}  {gm:<14}  {dp}")

    if a.links:
        print()
        for r in holes:
            if "m" in r:
                print(f"  hole {r['n']:>2} middle: https://www.google.com/maps/@{r['m'][0] / 1e6},{r['m'][1] / 1e6},19z/data=!3m1!1e3")

    nums = [r["n"] for r in holes]
    dupes = sorted({x for x in nums if nums.count(x) > 1})
    missing = sorted(set(range(1, 19)) - set(nums))
    no_green = [r[0] for r in report if r[4] is None]
    no_par = [r["n"] for r in holes if r["par"] is None]
    # Stroke indexes run 1..18 once each, so a single gap can be filled in.
    used = {r["hcp"] for r in holes if r["hcp"] is not None}
    gap = set(range(1, len(holes) + 1)) - used
    blank = [r for r in holes if r["hcp"] is None]
    if len(blank) == 1 and len(gap) == 1:
        blank[0]["hcp"] = gap.pop()
        print(f"  (hole {blank[0]['n']} had no stroke index; it must be {blank[0]['hcp']})")

    no_hcp = [r["n"] for r in holes if r["hcp"] is None]
    total = sum(r["len"] for r in holes)

    print(f"\nTotal hole-line length: {total} m")
    problems = []
    if missing:
        problems.append(f"missing holes {missing}")
    if dupes:
        problems.append(f"duplicate hole numbers {dupes} (multiple courses/tees?)")
    if no_green:
        problems.append(f"no green within {GREEN_MATCH_M} m for holes {no_green} (using the end of the hole line)")
    if shared:
        problems.append(f"holes sharing one green {shared} (mis-drawn hole lines?)")
    if no_par:
        problems.append(f"no par on holes {no_par} (add via --overrides)")
    if no_hcp:
        problems.append(f"no stroke index on holes {no_hcp} (optional; add via --overrides)")
    if not holes:
        verdict = "NOT MAPPED - no numbered holes; map it or use commercial data"
    elif missing or no_green or dupes or shared:
        verdict = "PARTIAL - fixable, see issues"
    else:
        verdict = "READY"
    print(f"Verdict: {verdict}")
    for p in problems:
        print("  -", p)

    maps = {r["n"]: r.pop("map") for r in holes if "map" in r}
    inferred = [r["n"] for r in holes if r.pop("fairway_inferred", False)]
    if a.maps and inferred:
        print(f"  (no fairway mapped, drew an inferred one: holes {inferred})")
    if a.maps:
        import os
        os.makedirs(a.maps, exist_ok=True)
        entries, size = [], 0
        for n, m in sorted(maps.items()):
            text = json.dumps(m, separators=(",", ":"))
            size += len(text)
            with open(os.path.join(a.maps, f"h{n}.json"), "w") as fh:
                fh.write(text)
            entries.append(f'    <jsonData id="{a.id}Map{n}" filename="h{n}.json"/>')
        with open(os.path.join(a.maps, "maps.xml"), "w") as fh:
            fh.write("<resources>\n" + "\n".join(entries) + "\n</resources>\n")
        pts = sum(len(s) // 2 for m in maps.values() for v in m["views"] for s in v["shapes"])
        print(f"Wrote {len(maps)} hole maps to {a.maps} ({size} bytes, {pts} shape points)")

    out = {"name": name, "src": "OpenStreetMap contributors (ODbL)", "holes": holes}
    if idx_src:
        out["idx_src"] = idx_src
    text = json.dumps(out, separators=(",", ":"))
    with open(a.out, "w") as fh:
        fh.write(text)
    print(f"\nWrote {a.out} ({len(text.encode())} bytes)")


if __name__ == "__main__":
    main()
