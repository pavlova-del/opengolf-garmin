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


def draw_radial_glow(canvas, cx, cy, radius, color, peak_alpha):
    size = canvas.size[0]
    layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    steps = 40
    for i in range(steps, 0, -1):
        frac = i / steps
        r = radius * frac
        a = int(peak_alpha * ((1.0 - frac) ** 1.8))
        if a <= 0:
            continue
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=(*color, a))
    canvas.alpha_composite(layer)


def make_background(size):
    """Deep midnight-forest gradient matching OpenGolf store assets."""
    img = Image.new("RGBA", (size, size), (7, 16, 13, 255))
    # Build smooth vertical + radial gradient at 256x256 then upscale cleanly
    gsize = 256
    grad = Image.new("RGBA", (gsize, gsize))
    px = grad.load()
    for y in range(gsize):
        ny = y / (gsize - 1)
        for x in range(gsize):
            nx = x / (gsize - 1)
            # Distance from subtle upper-center glow
            dx = (nx - 0.5) * 1.15
            dy = (ny - 0.44) * 1.15
            dist = min(1.0, math.hypot(dx, dy))
            glow = (1.0 - dist) ** 1.7

            r = int(5 + 11 * glow + 3 * (1 - ny))
            g = int(12 + 38 * glow + 8 * (1 - ny))
            b = int(11 + 24 * glow + 6 * (1 - ny))
            px[x, y] = (r, g, b, 255)
    img = grad.resize((size, size), Image.Resampling.BICUBIC)
    # Soft emerald spotlight behind the putting green
    draw_radial_glow(img, size * 0.50, size * 0.56, size * 0.46, (34, 197, 94), 52)
    draw_radial_glow(img, size * 0.56, size * 0.34, size * 0.30, (74, 222, 128), 22)
    return img


def make_vertical_gradient_fill(size, bbox, top_col, bot_col):
    """Create an RGBA image filled with a vertical linear gradient inside bbox."""
    x0, y0, x1, y1 = bbox
    h = max(1, int(y1 - y0))
    strip = Image.new("RGBA", (1, h))
    spx = strip.load()
    for y in range(h):
        t = y / max(1, h - 1)
        r = int(top_col[0] + (bot_col[0] - top_col[0]) * t)
        g = int(top_col[1] + (bot_col[1] - top_col[1]) * t)
        b = int(top_col[2] + (bot_col[2] - top_col[2]) * t)
        spx[0, y] = (r, g, b, 255)
    full = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    rect = strip.resize((max(1, int(x1 - x0)), h), Image.Resampling.BILINEAR)
    full.paste(rect, (int(x0), int(y0)))
    return full


def make_diagonal_gradient_fill(size, bbox, tl_col, br_col):
    x0, y0, x1, y1 = [int(v) for v in bbox]
    w, h = max(1, x1 - x0), max(1, y1 - y0)
    g = Image.new("RGBA", (128, 128))
    px = g.load()
    for y in range(128):
        for x in range(128):
            t = (x / 127.0) * 0.65 + (y / 127.0) * 0.35
            r = int(tl_col[0] + (br_col[0] - tl_col[0]) * t)
            g_c = int(tl_col[1] + (br_col[1] - tl_col[1]) * t)
            b = int(tl_col[2] + (br_col[2] - tl_col[2]) * t)
            px[x, y] = (r, g_c, b, 255)
    full = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    full.paste(g.resize((w, h), Image.Resampling.BILINEAR), (x0, y0))
    return full


def composite_masked(canvas, fill_img, mask_img):
    clipped = Image.new("RGBA", canvas.size, (0, 0, 0, 0))
    clipped.paste(fill_img, (0, 0), mask_img)
    canvas.alpha_composite(clipped)


def render_master_icon(size=2048, circular_badge=False):
    """
    Render the OpenGolf icon at high resolution.
    If circular_badge=True, applies a circular watch-medallion mask with a subtle
    emerald/titanium bezel ring and slightly bolder proportions for small sizes.
    """
    S = size
    cx, cy = S * 0.5, S * 0.5
    canvas = make_background(S)

    # Scale factor for hero artwork (slightly larger on small circular watch badges)
    k = 1.07 if circular_badge else 1.0

    def pt(nx, ny):
        """Map normalized [0..1] coords around center with scale k."""
        return (cx + (nx - 0.5) * S * k, cy + (ny - 0.5) * S * k)

    # ── 1. Subtle GPS rangefinder concentric rings & cardinal ticks ───────────
    ring_layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    rd = ImageDraw.Draw(ring_layer)

    ring_specs = [
        (0.425, (74, 222, 128, 34), max(2, int(S * 0.0055))),
        (0.325, (74, 222, 128, 48), max(2, int(S * 0.0050))),
        (0.215, (74, 222, 128, 36), max(2, int(S * 0.0045))),
    ]
    rcx, rcy = pt(0.50, 0.50)
    for r_norm, col, width in ring_specs:
        r = S * r_norm * k
        # Draw broken precision arcs for a modern GPS reticle look
        for start, end in [(-72, -18), (18, 72), (108, 162), (198, 252)]:
            rd.arc([rcx - r, rcy - r, rcx + r, rcy + r], start=start, end=end, fill=col, width=width)

    # 4 subtle compass / rangefinder ticks at N/E/S/W on outer ring
    if not circular_badge:
        r_outer = S * 0.425 * k
        tick_len = S * 0.032 * k
        tick_w = max(2, int(S * 0.007))
        tick_col = (74, 222, 128, 95)
        for ang_deg in (0, 90, 180, 270):
            ang = math.radians(ang_deg)
            x1 = rcx + math.cos(ang) * (r_outer - tick_len * 0.45)
            y1 = rcy + math.sin(ang) * (r_outer - tick_len * 0.45)
            x2 = rcx + math.cos(ang) * (r_outer + tick_len * 0.55)
            y2 = rcy + math.sin(ang) * (r_outer + tick_len * 0.55)
            rd.line([(x1, y1), (x2, y2)], fill=tick_col, width=tick_w)

    canvas.alpha_composite(ring_layer)

    # ── 2. Layered Golf Green (outer fringe + inner putting surface) ──────────
    # Outer turf shadow / fringe oval
    fringe_box = [*pt(0.145, 0.585), *pt(0.855, 0.855)]
    shadow_layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow_layer)
    sd.ellipse(
        [fringe_box[0], fringe_box[1] + S * 0.022, fringe_box[2], fringe_box[3] + S * 0.028],
        fill=(0, 0, 0, 145),
    )
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(S * 0.028))
    canvas.alpha_composite(shadow_layer)

    # Outer fringe gradient
    fringe_mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(fringe_mask).ellipse(fringe_box, fill=255)
    fringe_fill = make_vertical_gradient_fill(S, fringe_box, (22, 128, 68), (11, 66, 38))
    composite_masked(canvas, fringe_fill, fringe_mask)

    # Inner bright putting green
    green_box = [*pt(0.185, 0.605), *pt(0.815, 0.828)]
    green_mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(green_mask).ellipse(green_box, fill=255)
    green_fill = make_vertical_gradient_fill(S, green_box, (74, 222, 128), (21, 148, 72))
    composite_masked(canvas, green_fill, green_mask)

    # Subtle bright rim highlight along top edge of putting green
    rim_layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(rim_layer).arc(
        green_box, start=198, end=342, fill=(187, 247, 208, 120), width=max(2, int(S * 0.008))
    )
    canvas.alpha_composite(rim_layer)

    # Subtle fairway mowing stripe bands clipped inside the inner green
    stripe_layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    std = ImageDraw.Draw(stripe_layer)
    for i in range(-2, 5, 2):
        sx0 = cx + (i * 0.11 - 0.05) * S * k
        sx1 = sx0 + 0.065 * S * k
        skew = 0.07 * S * k
        poly = [
            (sx0 + skew, green_box[1] - 20),
            (sx1 + skew, green_box[1] - 20),
            (sx1 - skew, green_box[3] + 20),
            (sx0 - skew, green_box[3] + 20),
        ]
        std.polygon(poly, fill=(255, 255, 255, 22))
    composite_masked(canvas, stripe_layer, green_mask)

    # ── 3. Cup & Hole ─────────────────────────────────────────────────────────
    cup_cx, cup_cy = pt(0.455, 0.705)
    cup_rx = S * 0.068 * k
    cup_ry = S * 0.025 * k

    cup_layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    cd = ImageDraw.Draw(cup_layer)
    # Bright inner rim on bottom edge of hole (light catch)
    cd.ellipse(
        [cup_cx - cup_rx - S * 0.004, cup_cy - cup_ry - S * 0.002,
         cup_cx + cup_rx + S * 0.004, cup_cy + cup_ry + S * 0.006],
        fill=(134, 239, 172, 130),
    )
    # Deep dark hole interior
    cd.ellipse(
        [cup_cx - cup_rx, cup_cy - cup_ry, cup_cx + cup_rx, cup_cy + cup_ry],
        fill=(5, 24, 15, 255),
    )
    # Subtle cup liner ring inside
    cd.arc(
        [cup_cx - cup_rx * 0.88, cup_cy - cup_ry * 0.72,
         cup_cx + cup_rx * 0.88, cup_cy + cup_ry * 0.88],
        start=10, end=170, fill=(226, 232, 240, 90), width=max(2, int(S * 0.006)),
    )
    canvas.alpha_composite(cup_layer)

    # ── 4. Flagstick Shadow on Green ──────────────────────────────────────────
    p_shadow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    psd = ImageDraw.Draw(p_shadow)
    sh_end_x, sh_end_y = pt(0.66, 0.775)
    psd.polygon(
        [
            (cup_cx - S * 0.006, cup_cy - S * 0.003),
            (cup_cx + S * 0.008, cup_cy + S * 0.004),
            (sh_end_x, sh_end_y + S * 0.010),
            (sh_end_x - S * 0.014, sh_end_y - S * 0.002),
        ],
        fill=(4, 34, 18, 85),
    )
    p_shadow = p_shadow.filter(ImageFilter.GaussianBlur(S * 0.008))
    composite_masked(canvas, p_shadow, green_mask)

    # ── 5. Crisp Waving Flag (Coral-Red Gradient for Instant Golf Pop) ────────
    pole_top_x, pole_top_y = pt(0.455, 0.195)
    pole_bot_x, pole_bot_y = cup_cx, cup_cy + cup_ry * 0.35

    # Flag soft glow/shadow behind pennant
    f_top_l = (pole_top_x + S * 0.010, pole_top_y + S * 0.012)
    f_tip = pt(0.795, 0.320)
    f_bot_l = (pole_top_x + S * 0.010, pole_top_y + S * 0.258 * k)

    top_curve = cubic_bezier(
        f_top_l,
        pt(0.575, 0.165),
        pt(0.670, 0.305),
        f_tip,
        steps=48,
    )
    bot_curve = cubic_bezier(
        f_tip,
        pt(0.675, 0.445),
        pt(0.575, 0.365),
        f_bot_l,
        steps=48,
    )
    flag_poly = top_curve + bot_curve

    # Soft dark drop shadow behind flag
    flag_sh = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(flag_sh).polygon(
        [(x + S * 0.008, y + S * 0.016) for x, y in flag_poly],
        fill=(0, 0, 0, 115),
    )
    flag_sh = flag_sh.filter(ImageFilter.GaussianBlur(S * 0.016))
    canvas.alpha_composite(flag_sh)

    # Vibrant coral-to-crimson diagonal gradient fill on flag
    flag_mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(flag_mask).polygon(flag_poly, fill=255)
    xs = [p[0] for p in flag_poly]
    ys = [p[1] for p in flag_poly]
    flag_bbox = (min(xs), min(ys), max(xs), max(ys))
    flag_fill = make_diagonal_gradient_fill(S, flag_bbox, (255, 102, 82), (214, 34, 48))
    composite_masked(canvas, flag_fill, flag_mask)

    # Subtle specular wave highlight on the flag crest
    wave_hi = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    whd = ImageDraw.Draw(wave_hi)
    whd.ellipse([*pt(0.49, 0.19), *pt(0.63, 0.39)], fill=(255, 220, 200, 52))
    wave_hi = wave_hi.filter(ImageFilter.GaussianBlur(S * 0.025))
    composite_masked(canvas, wave_hi, flag_mask)

    # Subtle darker fold crease near flag waist
    wave_lo = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(wave_lo).ellipse([*pt(0.61, 0.27), *pt(0.72, 0.44)], fill=(120, 10, 20, 48))
    wave_lo = wave_lo.filter(ImageFilter.GaussianBlur(S * 0.022))
    composite_masked(canvas, wave_lo, flag_mask)

    # ── 6. Sleek White/Silver Flagstick ───────────────────────────────────────
    pole_w = S * (0.032 if circular_badge else 0.026) * k
    pole_layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    pd = ImageDraw.Draw(pole_layer)

    # Tapered flagstick polygon (slightly narrower at top)
    tw = pole_w * 0.44
    bw = pole_w * 0.52
    pole_poly = [
        (pole_top_x - tw, pole_top_y),
        (pole_top_x + tw, pole_top_y),
        (pole_bot_x + bw, pole_bot_y),
        (pole_bot_x - bw, pole_bot_y),
    ]
    # Left light side + right shaded side for cylindrical look
    pd.polygon(pole_poly, fill=(241, 245, 249, 255))
    pd.polygon(
        [
            (pole_top_x + tw * 0.15, pole_top_y),
            (pole_top_x + tw, pole_top_y),
            (pole_bot_x + bw, pole_bot_y),
            (pole_bot_x + bw * 0.15, pole_bot_y),
        ],
        fill=(186, 198, 210, 255),
    )
    # Finial ball cap at top of pole
    cap_r = pole_w * 0.72
    pd.ellipse(
        [pole_top_x - cap_r, pole_top_y - cap_r, pole_top_x + cap_r, pole_top_y + cap_r],
        fill=(248, 250, 252, 255),
    )
    pd.ellipse(
        [pole_top_x - cap_r * 0.45, pole_top_y - cap_r * 0.55,
         pole_top_x + cap_r * 0.15, pole_top_y + cap_r * 0.05],
        fill=(255, 255, 255, 255),
    )
    # Rounded bottom sitting in cup
    pd.ellipse(
        [pole_bot_x - bw, pole_bot_y - bw * 0.45, pole_bot_x + bw, pole_bot_y + bw * 0.45],
        fill=(203, 213, 225, 255),
    )
    canvas.alpha_composite(pole_layer)

    # ── 7. Crisp Golf Ball on the Green (bottom-left of cup) ──────────────────
    ball_cx, ball_cy = pt(0.305, 0.718)
    ball_r = S * (0.062 if circular_badge else 0.056) * k

    # Soft contact shadow under ball
    bsh = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(bsh).ellipse(
        [ball_cx - ball_r * 1.02, ball_cy + ball_r * 0.55,
         ball_cx + ball_r * 1.15, ball_cy + ball_r * 1.18],
        fill=(4, 34, 18, 140),
    )
    bsh = bsh.filter(ImageFilter.GaussianBlur(S * 0.012))
    canvas.alpha_composite(bsh)

    # 3D shaded sphere for golf ball
    ball_box = (ball_cx - ball_r, ball_cy - ball_r, ball_cx + ball_r, ball_cy + ball_r)
    ball_mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(ball_mask).ellipse(ball_box, fill=255)
    ball_fill = make_diagonal_gradient_fill(S, ball_box, (255, 255, 255), (176, 190, 204))
    composite_masked(canvas, ball_fill, ball_mask)

    # Subtle golf ball dimples (clean, minimal — visible at 512px, clean at 60px)
    if not circular_badge:
        dimple_layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        dd = ImageDraw.Draw(dimple_layer)
        dr = ball_r * 0.135
        dimples = [
            (0.0, 0.0), (0.36, -0.10), (-0.34, 0.14), (0.14, 0.38),
            (-0.14, -0.36), (0.48, 0.28), (-0.42, -0.24), (0.24, -0.46),
            (-0.26, 0.48), (0.56, -0.36),
        ]
        for dx_f, dy_f in dimples:
            dx = ball_cx + dx_f * ball_r
            dy = ball_cy + dy_f * ball_r
            dd.ellipse([dx - dr, dy - dr, dx + dr, dy + dr], fill=(148, 163, 184, 78))
        composite_masked(canvas, dimple_layer, ball_mask)

    # Specular highlight on top-left of golf ball
    spec_layer = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(spec_layer).ellipse(
        [ball_cx - ball_r * 0.62, ball_cy - ball_r * 0.68,
         ball_cx - ball_r * 0.02, ball_cy - ball_r * 0.14],
        fill=(255, 255, 255, 195),
    )
    spec_layer = spec_layer.filter(ImageFilter.GaussianBlur(S * 0.008))
    composite_masked(canvas, spec_layer, ball_mask)

    # ── 8. Subtle glowing cyan GPS pulse dot on the right fairway edge ────────
    if not circular_badge:
        gps_x, gps_y = pt(0.685, 0.675)
        draw_radial_glow(canvas, gps_x, gps_y, S * 0.055, (56, 189, 248), 110)
        gd = ImageDraw.Draw(canvas)
        gr = S * 0.017
        gd.ellipse([gps_x - gr * 1.45, gps_y - gr * 1.45, gps_x + gr * 1.45, gps_y + gr * 1.45],
                   fill=(255, 255, 255, 235))
        gd.ellipse([gps_x - gr, gps_y - gr, gps_x + gr, gps_y + gr],
                   fill=(14, 165, 233, 255))

    # ── 9. Subtle inner frame / circular medallion mask ───────────────────────
    if circular_badge:
        # Clip cleanly into a circle with a crisp subtle emerald-titanium rim
        pad = int(S * 0.02)
        cmask = Image.new("L", (S, S), 0)
        ImageDraw.Draw(cmask).ellipse([pad, pad, S - pad, S - pad], fill=255)
        out = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        out.paste(canvas, (0, 0), cmask)
        od = ImageDraw.Draw(out)
        od.ellipse([pad, pad, S - pad, S - pad], outline=(74, 222, 128, 175), width=max(4, int(S * 0.026)))
        return out
    else:
        # Full-bleed opaque 512x512 PNG for Connect IQ Store (Garmin applies platform mask)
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
