#!/usr/bin/env python3
"""
Generate cohesive OpenGolf app icons for:
  1. Garmin Connect IQ Store listing: store/icon.png (512x512, full-bleed square)
  2. Garmin Watch Launcher icons:
       - app/resources/launcher_icon.png (40x40)
       - app/resources-icon-{54,56,60,65,70}/launcher_icon.png

Rendered at 2048x2048 (4x+ supersampling) and downsampled with LANCZOS for razor-sharp edges.
"""
import math
import os
from PIL import Image, ImageDraw, ImageFilter

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STORE_DIR = os.path.join(ROOT_DIR, "store")
APP_DIR = os.path.join(ROOT_DIR, "app")


def cubic_bezier(p0, p1, p2, p3, steps=40):
    pts = []
    for i in range(steps + 1):
        t = i / steps
        mt = 1.0 - t
        x = (mt**3) * p0[0] + 3 * (mt**2) * t * p1[0] + 3 * mt * (t**2) * p2[0] + (t**3) * p3[0]
        y = (mt**3) * p0[1] + 3 * (mt**2) * t * p1[1] + 3 * mt * (t**2) * p2[1] + (t**3) * p3[1]
        pts.append((x, y))
    return pts


def make_sport_emerald_bg(size):
    """Vibrant athletic golf-green radial/diagonal gradient."""
    gsize = 256
    grad = Image.new("RGBA", (gsize, gsize))
    px = grad.load()
    for y in range(gsize):
        ny = y / (gsize - 1)
        for x in range(gsize):
            nx = x / (gsize - 1)
            t = max(0.0, min(1.0, nx * 0.42 + ny * 0.58))
            dist = min(1.0, math.hypot((nx - 0.44) * 1.15, (ny - 0.36) * 1.15))
            glow = (1.0 - dist) ** 1.9

            r = int(8 + 20 * (1.0 - t) + 28 * glow)
            g = int(112 + 78 * (1.0 - t) + 36 * glow)
            b = int(48 + 42 * (1.0 - t) + 20 * glow)
            px[x, y] = (min(255, r), min(255, g), min(255, b), 255)
    return grad.resize((size, size), Image.Resampling.BICUBIC)


def draw_thick_arc(draw, cx, cy, r, start_deg, end_deg, width, fill, steps=160):
    """Draw a smooth round-capped circular arc."""
    pts = []
    half = width / 2.0
    outer = []
    inner = []
    for i in range(steps + 1):
        ang = math.radians(start_deg + (end_deg - start_deg) * (i / steps))
        ca, sa = math.cos(ang), math.sin(ang)
        pts.append((cx + ca * r, cy + sa * r))
        outer.append((cx + ca * (r + half), cy + sa * (r + half)))
        inner.append((cx + ca * (r - half), cy + sa * (r - half)))
    draw.polygon(outer + list(reversed(inner)), fill=fill)
    for px, py in (pts[0], pts[-1]):
        draw.ellipse([px - half, py - half, px + half, py + half], fill=fill)


def build_emblem_mask(size, compact=False):
    """
    Build an alpha mask (0..255) of a bold, pure-white minimalist athletic golf
    emblem: sweeping putting green contour with elliptical cup cutout, tall clean
    flagstick, sharp athletic pennant flag, golf ball, and subtle open ring.
    """
    S = size
    cx, cy = S * 0.5, S * 0.5
    k = 1.08 if compact else 1.0

    def pt(nx, ny):
        return (cx + (nx - 0.5) * S * k, cy + (ny - 0.5) * S * k)

    mask = Image.new("L", (S, S), 0)
    d = ImageDraw.Draw(mask)

    # 1. Sweeping geometric putting green dome at bottom
    hill_left = pt(0.165, 0.725)
    hill_right = pt(0.835, 0.725)
    top_arc = cubic_bezier(
        hill_left,
        pt(0.32, 0.565),
        pt(0.68, 0.565),
        hill_right,
        steps=64,
    )
    bot_arc = cubic_bezier(
        hill_right,
        pt(0.74, 0.845),
        pt(0.26, 0.845),
        hill_left,
        steps=64,
    )
    d.polygon(top_arc + bot_arc, fill=255)

    # Crisp elliptical cup cutout in the putting green
    cup_cx, cup_cy = pt(0.455, 0.700)
    cup_rx = S * (0.094 if compact else 0.084) * k
    cup_ry = S * (0.036 if compact else 0.032) * k
    d.ellipse([cup_cx - cup_rx, cup_cy - cup_ry, cup_cx + cup_rx, cup_cy + cup_ry], fill=0)

    # 2. Clean open circular GPS/OpenGolf arc framing the left & top (store icon)
    if not compact:
        ring_r = S * 0.375 * k
        ring_w = S * 0.026 * k
        draw_thick_arc(d, cx, cy * 0.99, ring_r, start_deg=148, end_deg=328, width=ring_w, fill=255)

    # 3. Bold vertical flagstick anchored into the cup
    pole_w = S * (0.046 if compact else 0.038) * k
    pole_half = pole_w / 2.0
    pole_x = cup_cx
    pole_top_y = pt(0.455, 0.215)[1]
    pole_bot_y = cup_cy + cup_ry * 0.30

    d.rectangle([pole_x - pole_half, pole_top_y, pole_x + pole_half, pole_bot_y], fill=255)
    d.ellipse([pole_x - pole_half, pole_top_y - pole_half,
               pole_x + pole_half, pole_top_y + pole_half], fill=255)
    d.ellipse([pole_x - pole_half, pole_bot_y - pole_half * 0.8,
               pole_x + pole_half, pole_bot_y + pole_half * 0.8], fill=255)

    # 4. Crisp athletic pennant flag flying right
    f_top_x = pole_x + pole_half * 0.4
    f_top_y = pole_top_y + pole_half * 0.35
    f_bot_y = pt(0.455, 0.475)[1]
    f_tip = pt(0.825, 0.340)

    flag_top = cubic_bezier(
        (f_top_x, f_top_y),
        pt(0.60, 0.235),
        pt(0.71, 0.285),
        f_tip,
        steps=48,
    )
    flag_bot = cubic_bezier(
        f_tip,
        pt(0.70, 0.405),
        pt(0.59, 0.445),
        (f_top_x, f_bot_y),
        steps=48,
    )
    d.polygon(flag_top + flag_bot, fill=255)

    # 5. Clean minimalist golf ball with negative-space halo above left slope
    ball_cx, ball_cy = pt(0.285, 0.565)
    ball_r = S * (0.056 if compact else 0.048) * k
    halo = S * (0.022 if compact else 0.018) * k
    d.ellipse([ball_cx - ball_r - halo, ball_cy - ball_r - halo,
               ball_cx + ball_r + halo, ball_cy + ball_r + halo], fill=0)
    d.ellipse([ball_cx - ball_r, ball_cy - ball_r,
               ball_cx + ball_r, ball_cy + ball_r], fill=255)

    return mask


def render_master_icon(size=2048, circular_badge=False):
    S = size
    canvas = make_sport_emerald_bg(S)
    mask = build_emblem_mask(S, compact=circular_badge)

    # Subtle soft drop shadow beneath the white emblem
    shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    sh_alpha = mask.point(lambda v: int(v * 0.24))
    sh_layer = Image.new("RGBA", (S, S), (3, 32, 16, 255))
    shadow.paste(sh_layer, (0, int(S * 0.018)), sh_alpha)
    shadow = shadow.filter(ImageFilter.GaussianBlur(S * 0.020))
    canvas.alpha_composite(shadow)

    # Pure crisp white foreground mark
    white_fill = Image.new("RGBA", (S, S), (255, 255, 255, 255))
    emblem = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    emblem.paste(white_fill, (0, 0), mask)
    canvas.alpha_composite(emblem)

    if circular_badge:
        pad = int(S * 0.02)
        cmask = Image.new("L", (S, S), 0)
        ImageDraw.Draw(cmask).ellipse([pad, pad, S - pad, S - pad], fill=255)
        out = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        out.paste(canvas, (0, 0), cmask)
        ImageDraw.Draw(out).ellipse(
            [pad, pad, S - pad, S - pad],
            outline=(160, 255, 195, 110),
            width=max(4, int(S * 0.022)),
        )
        return out
    else:
        return canvas.convert("RGB")


def main():
    print("Rendering 512x512 Connect IQ Store icon...")
    store_master = render_master_icon(size=2048, circular_badge=False)
    store_icon = store_master.resize((512, 512), Image.Resampling.LANCZOS)
    store_icon_path = os.path.join(STORE_DIR, "icon.png")
    store_icon.save(store_icon_path, optimize=True)
    print(f"  Saved {store_icon_path} (512x512)")

    print("Rendering watch launcher icons (40, 54, 56, 60, 65, 70)...")
    watch_master = render_master_icon(size=2048, circular_badge=True)

    targets = [
        (40, os.path.join(APP_DIR, "resources", "launcher_icon.png")),
        (54, os.path.join(APP_DIR, "resources-icon-54", "launcher_icon.png")),
        (56, os.path.join(APP_DIR, "resources-icon-56", "launcher_icon.png")),
        (60, os.path.join(APP_DIR, "resources-icon-60", "launcher_icon.png")),
        (65, os.path.join(APP_DIR, "resources-icon-65", "launcher_icon.png")),
        (70, os.path.join(APP_DIR, "resources-icon-70", "launcher_icon.png")),
    ]
    for px_size, dest in targets:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        resized = watch_master.resize((px_size, px_size), Image.Resampling.LANCZOS)
        resized.save(dest, optimize=True)
        print(f"  Saved {dest} ({px_size}x{px_size})")


if __name__ == "__main__":
    main()
