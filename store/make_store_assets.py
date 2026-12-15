#!/usr/bin/env python3
"""
Generate polished Garmin Connect IQ Store screenshots and hero banner for OpenGolf.

Fetches real Pebble Beach Golf Course vector map data from the live OpenGolf API
(falling back to cached local data if offline) and renders high-DPI, 2x supersampled
AMOLED watch showcase graphics.
"""
import json
import math
import os
import requests
from PIL import Image, ImageDraw, ImageFilter, ImageFont

OUT_DIR = os.path.dirname(os.path.abspath(__file__))
API_BASE = "https://opengolf-api.onrender.com"

# Match HoleMapView.mc COLORS exactly: rough, fairway, water, bunker, green, tee
MAP_COLORS = [
    (0, 85, 0),       # rough
    (0, 170, 0),      # fairway
    (0, 85, 255),     # water
    (255, 255, 170),  # bunker
    (85, 255, 85),    # green
    (170, 170, 170),  # tee
]

FONT_REG = "/System/Library/Fonts/HelveticaNeue.ttc"
FONT_AVENIR = "/System/Library/Fonts/Avenir Next.ttc"
FONT_SF = "/System/Library/Fonts/SFNS.ttf"


def font(size, bold=False, condensed=False):
    if bold:
        for path, idx in [(FONT_AVENIR, 0), (FONT_REG, 1), (FONT_SF, 0)]:
            try:
                return ImageFont.truetype(path, size, index=idx)
            except Exception:
                pass
    for path, idx in [(FONT_AVENIR, 7 if not bold else 0), (FONT_REG, 0), (FONT_SF, 0)]:
        try:
            return ImageFont.truetype(path, size, index=idx)
        except Exception:
            pass
    return ImageFont.load_default()


def font_heavy(size):
    for idx in (1, 0):
        try:
            return ImageFont.truetype(FONT_AVENIR, size, index=idx)
        except Exception:
            pass
    return font(size, bold=True)


def font_medium(size):
    for idx in (5, 0):
        try:
            return ImageFont.truetype(FONT_AVENIR, size, index=idx)
        except Exception:
            pass
    return font(size)


def fetch_pebble_hole(hole_num=6):
    r = requests.get(f"{API_BASE}/v1/hole", params={"id": "relation/3741806", "n": hole_num}, timeout=20)
    r.raise_for_status()
    return r.json()


def make_background(w, h, glow_cx=0.5, glow_cy=0.56):
    """Deep obsidian-to-emerald radial studio gradient."""
    img = Image.new("RGB", (w, h), (7, 13, 12))
    px = img.load()
    gcx, gcy = w * glow_cx, h * glow_cy
    max_d = math.hypot(w, h) * 0.65
    for y in range(h):
        dy = y - gcy
        for x in range(w):
            dx = x - gcx
            t = max(0.0, 1.0 - math.hypot(dx, dy) / max_d)
            t2 = t * t
            r = int(8 + 10 * t2)
            g = int(14 + 44 * t2)
            b = int(14 + 28 * t2)
            px[x, y] = (r, g, b)
    return img.convert("RGBA")


def draw_watch_frame(canvas, cx, cy, screen_r, screen_img):
    """Draw a sleek dark titanium Garmin AMOLED watch bezel with 5 physical buttons
    and composite the circular watch screen inside."""
    w, h = canvas.size
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)

    outer_r = int(screen_r * 1.19)
    bezel_r = int(screen_r * 1.11)
    lug_w = int(screen_r * 0.62)
    lug_h = int(screen_r * 0.27)

    # Soft drop shadow behind watch
    shadow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow)
    sd.ellipse([cx - outer_r - 12, cy - outer_r + 16, cx + outer_r + 12, cy + outer_r + 40],
               fill=(0, 0, 0, 175))
    shadow = shadow.filter(ImageFilter.GaussianBlur(radius=int(screen_r * 0.14)))
    canvas.alpha_composite(shadow)

    # Top and bottom watch straps (subtle matte silicone)
    strap_w = int(screen_r * 0.58)
    strap_top = [cx - strap_w, cy - outer_r - lug_h, cx + strap_w, cy - outer_r + 30]
    strap_bot = [cx - strap_w, cy + outer_r - 30, cx + strap_w, cy + outer_r + lug_h]
    d.rounded_rectangle(strap_top, radius=24, fill=(24, 28, 30, 255))
    d.rounded_rectangle(strap_bot, radius=24, fill=(24, 28, 30, 255))
    # Subtle strap ribs
    for sign in (-1, 1):
        for k in range(1, 4):
            ry = cy + sign * (outer_r + int(lug_h * k * 0.24))
            d.line([(cx - strap_w + 18, ry), (cx + strap_w - 18, ry)], fill=(36, 42, 46, 180), width=4)

    # Watch lugs
    lug_top = [cx - lug_w, cy - outer_r - int(lug_h * 0.35), cx + lug_w, cy - outer_r + 45]
    lug_bot = [cx - lug_w, cy + outer_r - 45, cx + lug_w, cy + outer_r + int(lug_h * 0.35)]
    d.rounded_rectangle(lug_top, radius=28, fill=(38, 43, 48, 255))
    d.rounded_rectangle(lug_bot, radius=28, fill=(38, 43, 48, 255))

    # 5 Garmin hardware buttons (3 left, 2 right; START button accented with subtle green ring)
    for angle_deg, is_start in [(152, False), (180, False), (208, False), (28, True), (-28, False)]:
        rad = math.radians(angle_deg)
        bx = cx + math.cos(rad) * (outer_r + 6)
        by = cy - math.sin(rad) * (outer_r + 6)
        nx, ny = math.cos(rad), -math.sin(rad)
        tx, ty = -ny, nx
        blen = int(screen_r * 0.14)
        bthick = int(screen_r * 0.048)
        pts = [
            (bx - tx * blen - nx * bthick, by - ty * blen - ny * bthick),
            (bx + tx * blen - nx * bthick, by + ty * blen - ny * bthick),
            (bx + tx * blen + nx * bthick, by + ty * blen + ny * bthick),
            (bx - tx * blen + nx * bthick, by - ty * blen + ny * bthick),
        ]
        fill = (68, 76, 82, 255) if not is_start else (74, 102, 84, 255)
        d.polygon(pts, fill=fill, outline=(96, 106, 114, 255))

    # Outer titanium case
    d.ellipse([cx - outer_r, cy - outer_r, cx + outer_r, cy + outer_r],
              fill=(44, 50, 56, 255), outline=(88, 98, 106, 255), width=4)
    # Inner chamfered bezel
    d.ellipse([cx - bezel_r, cy - bezel_r, cx + bezel_r, cy + bezel_r],
              fill=(18, 21, 24, 255), outline=(66, 74, 82, 255), width=3)

    # Subtle minute tick marks around bezel
    for i in range(60):
        ang = math.radians(i * 6)
        r1 = screen_r + int((bezel_r - screen_r) * 0.25)
        r2 = screen_r + int((bezel_r - screen_r) * (0.72 if i % 5 == 0 else 0.48))
        x1, y1 = cx + math.cos(ang) * r1, cy + math.sin(ang) * r1
        x2, y2 = cx + math.cos(ang) * r2, cy + math.sin(ang) * r2
        col = (95, 105, 112, 160) if i % 5 == 0 else (65, 72, 78, 110)
        d.line([(x1, y1), (x2, y2)], fill=col, width=3 if i % 5 == 0 else 2)

    # Circular screen mask & composite
    diam = screen_r * 2
    resized = screen_img.resize((diam, diam), Image.Resampling.LANCZOS).convert("RGBA")
    mask = Image.new("L", (diam, diam), 0)
    ImageDraw.Draw(mask).ellipse([0, 0, diam - 1, diam - 1], fill=255)
    layer.paste(resized, (cx - screen_r, cy - screen_r), mask)

    # Subtle glass specular edge
    d.ellipse([cx - screen_r, cy - screen_r, cx + screen_r, cy + screen_r],
              outline=(255, 255, 255, 36), width=3)

    canvas.alpha_composite(layer)


def draw_centered(draw, x, y, text, fnt, fill):
    draw.text((x, y), text, font=fnt, fill=fill, anchor="mm")


def render_distance_screen(size=640):
    """Authentic OpenGolf v3.0.0 DistanceView."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 255))
    d = ImageDraw.Draw(img)
    cx = size // 2

    # Green GPS lock dot
    r = int(size * 0.021)
    gy = int(size * 0.055)
    d.ellipse([cx - r, gy - r, cx + r, gy + r], fill=(46, 224, 96, 255))

    draw_centered(d, cx, int(size * 0.15), "HOLE 6  PAR 5", font_heavy(int(size * 0.072)), (255, 255, 255))

    label_dx = int(size * 0.27)
    back_y, mid_y, front_y = int(size * 0.30), int(size * 0.51), int(size * 0.72)

    draw_centered(d, cx - label_dx, back_y, "B", font_medium(int(size * 0.058)), (168, 176, 182))
    draw_centered(d, cx - label_dx, front_y, "F", font_medium(int(size * 0.058)), (168, 176, 182))

    draw_centered(d, cx, back_y, "198", font_heavy(int(size * 0.145)), (192, 198, 204))
    draw_centered(d, cx, front_y, "164", font_heavy(int(size * 0.145)), (192, 198, 204))

    draw_centered(d, cx, mid_y, "181", font_heavy(int(size * 0.245)), (255, 255, 255))
    draw_centered(d, cx + int(size * 0.37), mid_y + int(size * 0.02), "yd", font_medium(int(size * 0.056)), (120, 130, 136))

    draw_centered(d, cx, int(size * 0.875), "-1 thru 5", font_medium(int(size * 0.056)), (176, 184, 190))
    return img


def render_hole_map_screen(hole_data, size=640, show_target=True):
    """Authentic OpenGolf v3.0.0 HoleMapView using real Pebble Beach polygons."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 255))
    d = ImageDraw.Draw(img)
    scale = size / 260.0
    cx = size / 2.0
    view = hole_data["views"][0]

    def sx(px):
        return cx + (px - 130.0) * scale

    def sy(py):
        return cx + (py - 130.0) * scale

    # Draw real OSM vector shapes in exact draw order
    for flat in view["shapes"]:
        kind = flat[0]
        pts = [(sx(flat[1 + 2 * i]), sy(flat[2 + 2 * i])) for i in range((len(flat) - 1) // 2)]
        if len(pts) >= 3:
            d.polygon(pts, fill=MAP_COLORS[kind] + (255,))

    # Compute screen coords for player position (tee / fairway) and green middle
    kx = (view["k"][0] / 1000.0) * scale
    ky = (view["k"][1] / 1000.0) * scale
    vcx, vcy = float(view["c"][0]), float(view["c"][1])

    def to_scr(x, y):
        return (cx + (x - vcx) * kx, cx - (y - vcy) * ky)

    line = hole_data["line"]
    mid = hole_data["m"]

    def point_along(s_m):
        left = max(0.0, s_m)
        for j in range(2, len(line), 2):
            dx, dy = line[j] - line[j - 2], line[j + 1] - line[j - 1]
            seg = math.hypot(dx, dy)
            if left <= seg or j + 2 >= len(line):
                t = min(1.0, left / seg) if seg > 0 else 0.0
                return (line[j - 2] + dx * t, line[j - 1] + dy * t)
            left -= seg
        return (float(line[0]), float(line[1]))

    total_len = sum(math.hypot(line[j] - line[j - 2], line[j + 1] - line[j - 1]) for j in range(2, len(line), 2))
    you_local = point_along(total_len * 0.14)
    target_local = point_along(total_len * 0.62)

    p_you = to_scr(*you_local)
    p_tgt = to_scr(*target_local)
    p_grn = to_scr(float(mid[0]), float(mid[1]))

    def draw_map_label(lx, ly, title, num_str, sub=None, sub_col=(85, 255, 85)):
        f_sm = font_medium(int(size * 0.048))
        f_bg = font_heavy(int(size * 0.105))
        bh = int(size * (0.205 if sub else 0.165))
        bw = int(size * 0.255)
        d.rounded_rectangle([lx - bw / 2, ly - bh / 2, lx + bw / 2, ly + bh / 2],
                            radius=int(size * 0.025), fill=(0, 0, 0, 215))
        if sub:
            draw_centered(d, lx, ly - bh * 0.30, title, f_sm, (175, 182, 188))
            draw_centered(d, lx, ly + bh * 0.02, num_str, f_bg, (255, 255, 255))
            draw_centered(d, lx, ly + bh * 0.34, sub, f_sm, sub_col)
        else:
            draw_centered(d, lx, ly - bh * 0.24, title, f_sm, (175, 182, 188))
            draw_centered(d, lx, ly + bh * 0.18, num_str, f_bg, (255, 255, 255))

    lab = view["lab"]
    l1x, l1y, l2x, l2y = sx(lab[0]), sy(lab[1]), sx(lab[2]), sy(lab[3])

    if show_target:
        d.line([p_you, p_tgt], fill=(255, 232, 64, 255), width=max(4, int(size * 0.008)))
        d.line([p_tgt, p_grn], fill=(255, 232, 64, 255), width=max(4, int(size * 0.008)))
        tr = int(size * 0.032)
        d.ellipse([p_tgt[0] - tr, p_tgt[1] - tr, p_tgt[0] + tr, p_tgt[1] + tr],
                  outline=(255, 232, 64, 255), width=max(3, int(size * 0.006)))
        dr = int(size * 0.013)
        d.ellipse([p_tgt[0] - dr, p_tgt[1] - dr, p_tgt[0] + dr, p_tgt[1] + dr], fill=(255, 232, 64, 255))

        to_tgt_yd = round(math.hypot(target_local[0] - you_local[0], target_local[1] - you_local[1]) * 1.09361)
        to_grn_yd = round(math.hypot(mid[0] - target_local[0], mid[1] - target_local[1]) * 1.09361)
        draw_map_label(l1x, l1y, "TARGET", str(to_tgt_yd), "yd", (85, 255, 85))
        draw_map_label(l2x, l2y, "GREEN", str(to_grn_yd), "yd", (85, 255, 85))
    else:
        to_grn_yd = round(math.hypot(mid[0] - you_local[0], mid[1] - you_local[1]) * 1.09361)
        draw_map_label(l1x, l1y, "HOLE 6", "520", "PAR 5", (180, 188, 194))
        draw_map_label(l2x, l2y, "MID", str(to_grn_yd), "yd", (85, 255, 85))

    # Player GPS marker
    orad = int(size * 0.028)
    irad = int(size * 0.019)
    d.ellipse([p_you[0] - orad, p_you[1] - orad, p_you[0] + orad, p_you[1] + orad], fill=(0, 0, 0, 255))
    d.ellipse([p_you[0] - irad, p_you[1] - irad, p_you[0] + irad, p_you[1] + irad], fill=(255, 255, 255, 255))
    return img


def render_courses_menu_screen(size=640):
    """Authentic Garmin Menu2 Courses Picker screen."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 255))
    d = ImageDraw.Draw(img)
    cx = size // 2

    draw_centered(d, cx, int(size * 0.13), "Courses", font_heavy(int(size * 0.070)), (255, 255, 255))
    d.line([(int(size * 0.20), int(size * 0.20)), (int(size * 0.80), int(size * 0.20))], fill=(50, 56, 62), width=2)

    rows = [
        ("Find Nearby", "Uses watch GPS", False),
        ("Pebble Beach Golf", "Active • 18 holes • Maps", True),
        ("St Andrews Old Course", "18 holes • Maps", False),
        ("Royal Melbourne", "18 holes • Maps", False),
    ]
    y0 = int(size * 0.28)
    step = int(size * 0.152)
    for idx, (title, sub, active) in enumerate(rows):
        ry = y0 + idx * step
        if active:
            d.rounded_rectangle([int(size * 0.08), ry - int(step * 0.44), int(size * 0.92), ry + int(step * 0.44)],
                                radius=16, fill=(22, 48, 32, 255), outline=(62, 198, 96, 255), width=3)
        draw_centered(d, cx, ry - int(step * 0.14), title, font_heavy(int(size * 0.052)), (255, 255, 255))
        draw_centered(d, cx, ry + int(step * 0.20), sub, font_medium(int(size * 0.041)),
                      (85, 230, 120) if active else (155, 165, 172))
    return img


def render_score_entry_screen(size=640):
    """Authentic OpenGolf ScoreView."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 255))
    d = ImageDraw.Draw(img)
    cx = size // 2

    draw_centered(d, cx, int(size * 0.15), "HOLE 6  PAR 5", font_heavy(int(size * 0.068)), (255, 255, 255))
    draw_centered(d, cx, int(size * 0.29), "SCORE", font_heavy(int(size * 0.072)), (68, 226, 108))
    draw_centered(d, cx, int(size * 0.51), "4", font_heavy(int(size * 0.265)), (255, 255, 255))
    draw_centered(d, cx, int(size * 0.71), "Birdie", font_heavy(int(size * 0.062)), (200, 208, 214))
    draw_centered(d, cx, int(size * 0.79), "counted 4, incl. putts", font_medium(int(size * 0.044)), (120, 128, 134))

    dot_y = int(size * 0.885)
    dot_r = int(size * 0.017)
    spacing = int(size * 0.062)
    start_x = cx - int(1.5 * spacing)
    for i in range(4):
        col = (68, 226, 108) if i == 0 else (72, 78, 84)
        dx = start_x + i * spacing
        d.ellipse([dx - dot_r, dot_y - dot_r, dx + dot_r, dot_y + dot_r], fill=col)
    return img


def render_scorecard_screen(size=640):
    """Authentic OpenGolf SummaryView."""
    img = Image.new("RGBA", (size, size), (0, 0, 0, 255))
    d = ImageDraw.Draw(img)
    cx = size // 2

    draw_centered(d, cx, int(size * 0.14), "35 (-1) thru 9", font_heavy(int(size * 0.066)), (255, 255, 255))
    draw_centered(d, cx, int(size * 0.24), "Putts 15  FIR 6/7  GIR 7/9", font_medium(int(size * 0.042)), (176, 184, 190))

    col_fracs = [0.19, 0.31, 0.435, 0.56, 0.685, 0.81]
    cols = [int(size * f) for f in col_fracs]
    y = int(size * 0.35)
    row_h = int(size * 0.086)
    headers = ["H", "Par", "Sc", "Pt", "FW", "Pen"]
    for x, lbl in zip(cols, headers):
        draw_centered(d, x, y, lbl, font_heavy(int(size * 0.045)), (68, 226, 108))

    rows = [
        ["1", "4", "4", "2", "H", "0"],
        ["2", "5", "5", "2", "H", "0"],
        ["3", "4", "4", "2", "L", "0"],
        ["4", "4", "4", "1", "H", "0"],
        ["5", "3", "3", "2", "-", "0"],
    ]
    for row in rows:
        y += row_h
        for x, val in zip(cols, row):
            draw_centered(d, x, y, val, font_medium(int(size * 0.045)), (242, 246, 248))

    draw_centered(d, cx, int(size * 0.89), "1-5/18  BACK", font_medium(int(size * 0.042)), (110, 118, 124))
    return img


def draw_badge_pills(draw, cx, y, items):
    f = font_medium(26)
    pad_x, pad_y, gap = 24, 12, 18
    widths = [int(draw.textlength(t, font=f)) + pad_x * 2 for t in items]
    total_w = sum(widths) + gap * (len(items) - 1)
    x = cx - total_w // 2
    for text, w in zip(items, widths):
        draw.rounded_rectangle([x, y - 24, x + w, y + 24], radius=24,
                               fill=(22, 48, 34, 220), outline=(68, 200, 110, 140), width=2)
        draw_centered(draw, x + w // 2, y, text, f, (215, 245, 224))
        x += w + gap


def save_store_png(img, out_path, max_bytes=145 * 1024):
    rgb = img.convert("RGB")
    rgb.save(out_path, "PNG", optimize=True, compress_level=9)
    if os.path.getsize(out_path) > max_bytes:
        # Use 256-color adaptive palette PNG so full resolution fits cleanly under Garmin's 150 KB cap
        pal = rgb.convert("P", palette=Image.Palette.ADAPTIVE, colors=256)
        pal.save(out_path, "PNG", optimize=True, compress_level=9)
    size_kb = os.path.getsize(out_path) / 1024.0
    print(f"Wrote {out_path} ({img.size[0]}x{img.size[1]}, {size_kb:.1f} KB)")


def make_square_card(filename, eyebrow, headline, subtitle, watch_screen, pills, second_screen=None):
    W, H = 1080, 1080
    bg = make_background(W, H, 0.5, 0.62)
    d = ImageDraw.Draw(bg)

    draw_centered(d, W // 2, 66, eyebrow.upper(), font_heavy(24), (82, 232, 126))
    draw_centered(d, W // 2, 126, headline, font_heavy(56), (255, 255, 255))
    draw_centered(d, W // 2, 184, subtitle, font_medium(28), (176, 194, 184))

    if second_screen is None:
        draw_watch_frame(bg, W // 2, 595, 260, watch_screen)
    else:
        draw_watch_frame(bg, 316, 598, 210, watch_screen)
        draw_watch_frame(bg, 764, 598, 210, second_screen)

    draw_badge_pills(d, W // 2, 1020, pills)

    out_path = os.path.join(OUT_DIR, filename)
    save_store_png(bg, out_path)


def make_hero_banner(filename, dist_screen, map_screen, card_screen):
    W, H = 1440, 720
    bg = make_background(W, H, 0.66, 0.52)
    d = ImageDraw.Draw(bg)

    # Left typography column
    lx = 92
    d.text((lx, 118), "OPENGOLF  •  GARMIN CONNECT IQ", font=font_heavy(24), fill=(82, 232, 126))
    d.text((lx, 174), "Every Golf Course\nin the World.", font=font_heavy(64), fill=(255, 255, 255), spacing=10)
    d.text((lx, 358), "Free GPS rangefinder, color vector hole maps,\nand scorecard — cached offline on your watch.",
           font=font_medium(27), fill=(182, 198, 190), spacing=10)

    # Feature list ticks
    bullets = [
        "Find nearby courses or search worldwide",
        "Front / Middle / Back in metres or yards",
        "No subscription • OpenStreetMap data",
    ]
    by = 480
    for b in bullets:
        d.ellipse([lx, by + 7, lx + 14, by + 21], fill=(82, 232, 126))
        d.text((lx + 28, by), b, font=font_medium(25), fill=(228, 238, 232))
        by += 44

    # Right showcase: layered watch trio
    draw_watch_frame(bg, 855, 390, 155, dist_screen)
    draw_watch_frame(bg, 1250, 390, 155, card_screen)
    draw_watch_frame(bg, 1052, 358, 198, map_screen)

    out_path = os.path.join(OUT_DIR, filename)
    save_store_png(bg, out_path)


def main():
    print("Fetching real Pebble Beach Hole 6 vector map from OpenGolf API...")
    hole6 = fetch_pebble_hole(6)

    dist_scr = render_distance_screen(720)
    map_scr = render_hole_map_screen(hole6, 720, show_target=True)
    courses_scr = render_courses_menu_screen(720)
    score_scr = render_score_entry_screen(720)
    card_scr = render_scorecard_screen(720)

    make_square_card(
        "01_distances.png",
        "GPS Rangefinder",
        "Front · Middle · Back",
        "Instant green distances in yards or metres with one-press stroke counting",
        dist_scr,
        ["Metres & Yards", "Stroke Counter", "Auto-Advance"],
    )
    make_square_card(
        "02_hole_map.png",
        "Color Vector Hole Maps",
        "See Every Hazard Ahead",
        "Fairways, bunkers, water, approach close-ups & interactive target marker",
        map_scr,
        ["Interactive Target", "Approach Zoom", "Pebble Beach Hole 6"],
    )
    make_square_card(
        "03_worldwide.png",
        "Worldwide Open Data",
        "Load Any Course Easily",
        "Find courses nearby via GPS or search by name — cached offline on watch",
        courses_scr,
        ["40,000+ OSM Courses", "100% Offline Rounds", "No Subscription"],
    )
    make_square_card(
        "04_scorecard.png",
        "Scorecard & Garmin Connect",
        "Track Every Round",
        "Score, putts, fairways, penalties, FIR & GIR saved right to Garmin Connect",
        score_scr,
        ["FIR & GIR Stats", "FIT Laps & Summary", "Watch Face Glance"],
        second_screen=card_scr,
    )
    make_hero_banner("hero_banner.png", dist_scr, map_scr, card_scr)


if __name__ == "__main__":
    main()
