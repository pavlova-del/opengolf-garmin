#!/usr/bin/env python3
"""
preview_maps.py - Render the per-hole diagrams the way the watch draws them
(260 px round screen, same colours) into one PNG for a quick visual check.
Each hole's whole-hole view shows target mode: you a third of the way up the hole, the target
halfway to the green (at most 150 m), and the TARGET / GREEN labels with default club suggestions (Arial Bold stands in for the
watch's Roboto).

    python preview_maps.py app/resources/courses/burns map_preview.png
"""
import json
import math
import os
import re
import sys

from PIL import Image, ImageDraw, ImageFont

# Same order and colours as HoleMapView.mc: rough, fairway, water, bunker, green, tee.
COLORS = [(0, 85, 0), (0, 170, 0), (0, 85, 255), (255, 255, 170), (85, 255, 85), (170, 170, 170)]
SIZE, GAP, COLS = 260, 12, 6
FONT = "/System/Library/Fonts/Supplemental/Arial Bold.ttf"
# Sized to match FR255 text widths ("TARGET" 53 px in XTINY, "166" 45 px in MEDIUM).
XTINY, MEDIUM = ImageFont.truetype(FONT, 13), ImageFont.truetype(FONT, 27)
XTINY_HEIGHT, MEDIUM_HEIGHT = 19, 37  # FR255 font heights, used for line spacing
YOU_AT, TARGET_AHEAD_M = 0.33, 150


def along(line, s):
    """Point at arc length s along a flat [x0, y0, x1, y1, ...] polyline."""
    pts = [(line[i], line[i + 1]) for i in range(0, len(line), 2)]
    for a, b in zip(pts, pts[1:]):
        seg = math.dist(a, b)
        if s <= seg:
            t = s / seg if seg else 0
            return a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t
        s -= seg
    return pts[-1]


def load_clubs(xml_path):
    """Default club carries from app/resources/clubs.xml, as [(metres, short name)]."""
    short = {"Driver": "Dr", "Hybrid": "Hy"}
    found = re.findall(r'<property id="club(\w+)" type="number">(\d+)</property>', open(xml_path).read())
    return sorted((int(d), short.get(k, k)) for k, d in found if int(d) > 0)


def club_for(clubs, d, from_tee=False):
    # Mirrors Clubs.suggest(): nearest carry, longer club on a tie, nothing under 20 m,
    # driver only from the tee.
    options = [c for c in clubs if from_tee or c[1] != "Dr"]
    if d < 20 or not options:
        return None
    return min(reversed(options), key=lambda c: abs(c[0] - d))[1]


def label(d, x, y, title, value, club):
    # Mirrors HoleMapView.label(): lines stacked by font height over one black box.
    small, big = XTINY_HEIGHT, MEDIUM_HEIGHT
    height = small + big + (small if club else 0)
    width = max(d.textlength(title, font=XTINY), d.textlength(value, font=MEDIUM)) + 6
    top = y - height // 2
    d.rectangle((x - width / 2, top, x + width / 2, top + height), fill=(0, 0, 0))
    lines = [(title, XTINY, 0, (170, 170, 170)), (value, MEDIUM, small, (255, 255, 255))]
    if club:
        lines.append((club, XTINY, small + big, (0, 255, 0)))
    for text, font, dy, fill in lines:
        d.text((x, top + dy), text, font=font, fill=fill, anchor="mt")


def render(m, view, clubs):
    face = Image.new("RGB", (SIZE, SIZE), (0, 0, 0))
    d = ImageDraw.Draw(face)
    for s in view["shapes"]:
        d.polygon([(s[1 + 2 * j], s[2 + 2 * j]) for j in range(len(s) // 2)], fill=COLORS[s[0]])

    kx, ky = view["k"][0] / 1000, view["k"][1] / 1000
    screen = lambda p: (SIZE / 2 + (p[0] - view["c"][0]) * kx, SIZE / 2 - (p[1] - view["c"][1]) * ky)
    line = m["line"]
    length = sum(math.dist((line[i], line[i + 1]), (line[i + 2], line[i + 3])) for i in range(0, len(line) - 2, 2))
    # Whole hole: you a third of the way up. Close-up: you 160 m out.
    you_s = length * YOU_AT if view["s0"] == 0 else length - 160
    you = along(line, you_s)
    target = along(line, you_s + min(TARGET_AHEAD_M, (length - you_s) / 2))
    green = m["m"]
    p, t, g = screen(you), screen(target), screen(green)

    d.line([t, g], fill=(255, 255, 0), width=2)
    d.line([p, t], fill=(255, 255, 0), width=2)
    d.ellipse((t[0] - 8, t[1] - 8, t[0] + 8, t[1] + 8), outline=(255, 255, 0), width=1)
    d.ellipse((t[0] - 3, t[1] - 3, t[0] + 3, t[1] + 3), fill=(255, 255, 0))
    lx, ly, rx, ry = view["lab"]
    to_target, to_green = round(math.dist(you, target)), round(math.dist(target, green))
    label(d, lx, ly, "TARGET", str(to_target), club_for(clubs, to_target))
    label(d, rx, ry, "GREEN", str(to_green), club_for(clubs, to_green))
    d.ellipse((p[0] - 7, p[1] - 7, p[0] + 7, p[1] + 7), fill=(0, 0, 0))
    d.ellipse((p[0] - 5, p[1] - 5, p[0] + 5, p[1] + 5), fill=(255, 255, 255))
    return face


def main():
    src, dst = sys.argv[1], sys.argv[2]
    # Club suggestions were removed in app 2.0; keep showing them if the settings return.
    clubs_xml = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app", "resources", "clubs.xml")
    clubs = load_clubs(clubs_xml) if os.path.exists(clubs_xml) else []
    files = sorted((f for f in os.listdir(src) if f.startswith("h") and f.endswith(".json")),
                   key=lambda f: int(f[1:-5]))
    tiles = []
    for name in files:
        m = json.load(open(os.path.join(src, name)))
        for v, view in enumerate(m["views"]):
            tiles.append((f"Hole {name[1:-5]}" + (" close-up" if v else ""), m, view))
    rows = (len(tiles) + COLS - 1) // COLS
    sheet = Image.new("RGB", (COLS * (SIZE + GAP) + GAP, rows * (SIZE + GAP + 18) + GAP), (40, 40, 40))
    draw_sheet = ImageDraw.Draw(sheet)
    mask = Image.new("L", (SIZE, SIZE), 0)
    ImageDraw.Draw(mask).ellipse((0, 0, SIZE - 1, SIZE - 1), fill=255)
    for i, (title, m, view) in enumerate(tiles):
        face = render(m, view, clubs)
        x, y = GAP + (i % COLS) * (SIZE + GAP), GAP + (i // COLS) * (SIZE + GAP + 18)
        sheet.paste(face, (x, y + 18), mask)
        draw_sheet.text((x + SIZE // 2 - 34, y), title, fill=(230, 230, 230))
    sheet.save(dst)
    print(f"Wrote {dst}")


if __name__ == "__main__":
    main()
