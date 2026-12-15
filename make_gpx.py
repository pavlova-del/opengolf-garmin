#!/usr/bin/env python3
"""
make_gpx.py - Turn a course JSON from extract_course.py into a GPX track that
walks every hole (tee -> front -> middle of green, then on to the next tee),
for GPS playback in the Connect IQ simulator.

    python make_gpx.py app/resources/courses/burns.json burns_walk.gpx
"""
import json
import math
import sys
from datetime import datetime, timedelta, timezone

WALK_MS = 1.4       # walking pace, m/s
STEP_S = 2          # one track point every STEP_S seconds
GREEN_PAUSE_S = 60  # time spent on each green


def ll(e6):
    return e6[0] / 1e6, e6[1] / 1e6


def metres(a, b):
    dy = math.radians(b[0] - a[0]) * 6371008.8
    dx = math.radians(b[1] - a[1]) * 6371008.8 * math.cos(math.radians(a[0]))
    return math.hypot(dx, dy)


def main():
    src, dst = sys.argv[1], sys.argv[2]
    holes = json.load(open(src))["holes"]
    t = datetime(2026, 1, 1, 8, 0, tzinfo=timezone.utc)
    pts = []

    def walk(a, b):
        nonlocal t
        n = max(1, round(metres(a, b) / (WALK_MS * STEP_S)))
        for k in range(1, n + 1):
            t += timedelta(seconds=STEP_S)
            pts.append((a[0] + (b[0] - a[0]) * k / n, a[1] + (b[1] - a[1]) * k / n, t))

    here = ll(holes[0]["tee"])
    pts.append((*here, t))
    for h in holes:
        for key in ("tee", "f", "m"):
            if key in h:
                walk(here, ll(h[key]))
                here = ll(h[key])
        t += timedelta(seconds=GREEN_PAUSE_S)
        pts.append((*here, t))

    with open(dst, "w") as fh:
        fh.write('<?xml version="1.0" encoding="UTF-8"?>\n'
                 '<gpx version="1.1" creator="make_gpx.py" xmlns="http://www.topografix.com/GPX/1/1">\n'
                 '<trk><name>Course walk</name><trkseg>\n')
        for lat, lon, ts in pts:
            fh.write(f'<trkpt lat="{lat:.7f}" lon="{lon:.7f}"><time>{ts:%Y-%m-%dT%H:%M:%SZ}</time></trkpt>\n')
        fh.write("</trkseg></trk></gpx>\n")
    print(f"Wrote {dst}: {len(pts)} points, {(t - pts[0][2]).seconds // 60} min")


if __name__ == "__main__":
    main()
