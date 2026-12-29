"""Shapes drawn from free satellite photos, for holes OpenStreetMap has as a line only.

One file per course in server/drawn/, named after its OpenStreetMap ID. Hole lines, numbers and
pars always come from OpenStreetMap, and anything mapped there wins over what is drawn here, so a
file goes out of use by itself as people map the course. The greens and tees are plain circles at
the ends of the hole line, marked "estimated": they give a middle, but no front or back.
"""
import json
import math
import os
import re

import extract_course

FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "drawn")
SAME_PLACE_M = 25     # OpenStreetMap's own green or tee this close to the line's end is the hole's
MOVED_M = 15          # a drawn green or tee this far from the line's end belongs to an older line


def _load(osm_id: str):
    try:
        with open(os.path.join(FOLDER, osm_id.replace("/", "_") + ".json"), encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return None


def _metres(a, b) -> float:
    return math.hypot((a[0] - b[0]) * 111195, (a[1] - b[1]) * 111195 * math.cos(math.radians(a[0])))


def _middle(ring) -> tuple:
    return sum(p[0] for p in ring) / len(ring), sum(p[1] for p in ring) / len(ring)


def _along(line: list, step: float = 5.0):
    """Points along the middle part of a hole line, where its fairway is."""
    pts = []
    for a, b in zip(line, line[1:]):
        k = max(1, int(_metres(a, b) / step))
        pts += [(a[0] + (b[0] - a[0]) * i / k, a[1] + (b[1] - a[1]) * i / k) for i in range(k)]
    return pts[int(len(pts) * 0.4):int(len(pts) * 0.8)]


def _is_mapped(kind: str, line: list, mapped: list) -> bool:
    if kind == "fairway":
        mid = _along(line)
        return sum(any(extract_course.inside(p, r) for r in mapped) for p in mid) > len(mid) * 0.4
    end = line[-1] if kind == "green" else line[0]
    return any(_metres(_middle(r), end) <= SAME_PLACE_M for r in mapped)


def add_missing(osm_id: str, feats: list) -> tuple:
    """(features with the drawn shapes added, credit line or None when nothing was added)."""
    drawn = _load(osm_id)
    if not drawn:
        return feats, None
    lines, mapped = {}, {"green": [], "tee": [], "fairway": []}
    for f in feats:
        kind = f.get("tags", {}).get("golf")
        if kind == "hole" and f["type"] == "way":
            m = re.match(r"\d+", f["tags"].get("ref", ""))
            line = extract_course.rings_ll(f)[0]
            if m and len(line) >= 2:
                lines[int(m.group())] = line
        elif kind in mapped:
            mapped[kind] += [r for r in extract_course.rings_ll(f) if len(r) >= 3]
    extra = []
    for hole in drawn["holes"]:
        line = lines.get(hole["n"])
        if line is None:
            continue
        for kind in mapped:
            ring = hole.get(kind)
            if not ring or _is_mapped(kind, line, mapped[kind]):
                continue
            end = {"green": line[-1], "tee": line[0]}.get(kind)
            if end and _metres(_middle(ring), end) > MOVED_M:
                continue
            geometry = [{"lat": la, "lon": lo} for la, lo in ring + ring[:1]]
            lats, lons = [p["lat"] for p in geometry], [p["lon"] for p in geometry]
            extra.append({
                "type": "way", "id": -(len(extra) + 1), "tags": {"golf": kind, "estimated": "yes"},
                "geometry": geometry,
                "bounds": {"minlat": min(lats), "maxlat": max(lats), "minlon": min(lons), "maxlon": max(lons)},
            })
    return (feats + extra, drawn["src"]) if extra else (feats, None)
