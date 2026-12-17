#!/usr/bin/env python3
"""
End-to-end On-Demand AI Satellite Golf-Course Extractor.

Pipeline:
  1. Resolve course bbox (via OSM ID or explicit --bbox)
  2. Fetch legal high-resolution orthophoto via ImageryRouter (free US NAIP, or UP42 Pleiades)
  3. Run tiled GolfUNet inference with overlap blending + 4x flip TTA
  4. Vectorize predicted masks into OSM-compatible golf polygons with area priors
  5. Feed polygons into OpenGolf's CourseService.build_bundle() -> watch-ready JSON (holes + vector maps)
  6. Render a side-by-side visual QA overlay PNG for human/automated inspection

Example:
  python3 -m ai_extractor.extract --osm-id way/300710013
"""
import argparse
import json
import os
import sys
import time

import cv2
import numpy as np
import requests
import torch
from PIL import Image, ImageDraw

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

from server.app import CourseService
from ai_extractor.imagery import ImageryRouter, USER_AGENT
from ai_extractor.model import CLASS_COLORS, CLASS_NAMES, NUM_CLASSES, GolfUNet, select_device
from ai_extractor.train import normalize_rgb

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CKPT = os.path.join(BASE_DIR, "checkpoints", "golf_unet.pt")
OUT_DIR = os.path.join(BASE_DIR, "out")

# Physical area bounds (m^2) to filter noisy speckles and oversized false positives.
AREA_BOUNDS_M2 = {
    1: (450.0, 90000.0),   # fairway
    2: (115.0, 2200.0),    # green
    3: (22.0, 950.0),      # tee
    4: (14.0, 2500.0),     # bunker
    5: (80.0, 200000.0),   # water
}

# Minimum class probability threshold for crisp contours
PROB_THRESH = {
    1: 0.26,  # fairway
    2: 0.30,  # green
    3: 0.38,  # tee
    4: 0.36,  # bunker
    5: 0.42,  # water
}

# Fairway polygons larger than this (m^2) are likely 2+ merged parallel fairways and get split.
MAX_SINGLE_FAIRWAY_M2 = 18000.0


def load_model(ckpt_path: str, device: torch.device) -> GolfUNet:
    model = GolfUNet(num_classes=NUM_CLASSES, pretrained=False).to(device)
    ckpt = torch.load(ckpt_path, map_location=device, weights_only=False)
    model.load_state_dict(ckpt["model_state"])
    model.eval()
    return model


@torch.no_grad()
def predict_tiled(model: GolfUNet, rgb: np.ndarray, device: torch.device, tile_size: int = 512, stride: int = 384, tta: bool = True) -> np.ndarray:
    """Sliding-window inference with Gaussian-weighted overlap blending and optional 4x flip TTA."""
    h, w = rgb.shape[:2]
    acc = np.zeros((NUM_CLASSES, h, w), dtype=np.float32)
    wsum = np.zeros((h, w), dtype=np.float32)

    # Smooth feather window to eliminate tile seam artifacts
    wy = np.hanning(tile_size + 2)[1:-1].astype(np.float32)
    wx = np.hanning(tile_size + 2)[1:-1].astype(np.float32)
    win = np.outer(wy, wx) + 0.05

    ys = list(range(0, max(1, h - tile_size + 1), stride))
    xs = list(range(0, max(1, w - tile_size + 1), stride))
    if ys[-1] + tile_size < h:
        ys.append(max(0, h - tile_size))
    if xs[-1] + tile_size < w:
        xs.append(max(0, w - tile_size))

    for y0 in ys:
        for x0 in xs:
            tile = rgb[y0:y0 + tile_size, x0:x0 + tile_size]
            th, tw = tile.shape[:2]
            if th < tile_size or tw < tile_size:
                tile = np.pad(tile, ((0, tile_size - th), (0, tile_size - tw), (0, 0)), mode="reflect")

            if tta:
                batch = torch.stack([
                    normalize_rgb(tile),
                    normalize_rgb(np.fliplr(tile).copy()),
                    normalize_rgb(np.flipud(tile).copy()),
                    normalize_rgb(np.fliplr(np.flipud(tile)).copy()),
                ]).to(device)
                p = torch.softmax(model(batch), dim=1).cpu().numpy()
                p_avg = (
                    p[0]
                    + p[1][:, :, ::-1]
                    + p[2][:, ::-1, :]
                    + p[3][:, ::-1, ::-1]
                ) * 0.25
            else:
                inp = normalize_rgb(tile).unsqueeze(0).to(device)
                p_avg = torch.softmax(model(inp), dim=1)[0].cpu().numpy()

            w_crop = win[:th, :tw]
            acc[:, y0:y0 + th, x0:x0 + tw] += p_avg[:, :th, :tw] * w_crop
            wsum[y0:y0 + th, x0:x0 + tw] += w_crop

    return acc / np.maximum(wsum, 1e-6)


def rasterize_boundary_mask(geojson_geom: dict, img_res, buffer_px: int = 12):
    """Rasterize the OSM course outer boundary polygon to mask out surrounding houses/roads."""
    if not geojson_geom:
        return None
    h, w = img_res.rgb.shape[:2]
    mask = np.zeros((h, w), dtype=np.uint8)
    gtype = geojson_geom.get("type")
    coords = geojson_geom.get("coordinates") or []
    polys = [coords] if gtype == "Polygon" else (coords if gtype == "MultiPolygon" else [])
    for poly in polys:
        if not poly:
            continue
        outer = poly[0]
        pts = np.array([img_res.ll_to_px(lat, lon) for lon, lat in outer], dtype=np.int32)
        cv2.fillPoly(mask, [pts], 255)
        for hole_ring in poly[1:]:
            hpts = np.array([img_res.ll_to_px(lat, lon) for lon, lat in hole_ring], dtype=np.int32)
            cv2.fillPoly(mask, [hpts], 0)
    if mask.sum() == 0:
        return None
    if buffer_px > 0:
        k = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (buffer_px * 2 + 1, buffer_px * 2 + 1))
        mask = cv2.dilate(mask, k)
    return mask > 0


def split_merged_fairway_contour(cnt: np.ndarray, shape_hw: tuple, px_area: float) -> list:
    """Split oversized merged parallel-fairway blobs via distance-transform peak watershed."""
    x, y, bw, bh = cv2.boundingRect(cnt)
    pad = 4
    x0, y0 = max(0, x - pad), max(0, y - pad)
    x1, y1 = min(shape_hw[1], x + bw + pad), min(shape_hw[0], y + bh + pad)
    sub = np.zeros((y1 - y0, x1 - x0), dtype=np.uint8)
    shifted = cnt - np.array([[[x0, y0]]], dtype=cnt.dtype)
    cv2.drawContours(sub, [shifted], -1, 255, thickness=-1)

    dist = cv2.distanceTransform(sub, cv2.DIST_L2, 5)
    # Local distance maxima separated by >= 31 px (~18 m) act as fairway corridor seeds
    dilated = cv2.dilate(dist, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (31, 31)))
    peaks = ((dist == dilated) & (dist >= 8.0)).astype(np.uint8)
    n_labels, markers = cv2.connectedComponents(peaks)
    if n_labels <= 2:
        return [cnt]

    # Run watershed on inverted distance map
    ws_img = cv2.cvtColor(np.clip(255.0 - dist * 6.0, 0, 255).astype(np.uint8), cv2.COLOR_GRAY2BGR)
    markers = markers + 1
    markers[sub == 0] = 1
    markers[(sub > 0) & (peaks == 0)] = 0
    cv2.watershed(ws_img, markers)

    out = []
    for lbl in range(2, n_labels + 1):
        part = ((markers == lbl) & (sub > 0)).astype(np.uint8) * 255
        sub_cnts, _ = cv2.findContours(part, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        for sc in sub_cnts:
            if cv2.contourArea(sc) * px_area >= AREA_BOUNDS_M2[1][0]:
                out.append(sc + np.array([[[x0, y0]]], dtype=sc.dtype))
    return out or [cnt]


def vectorize_to_osm_features(probs: np.ndarray, img_res, boundary_mask=None) -> tuple:
    """Convert class probabilities [C, H, W] into OSM-compatible feature dicts."""
    px_area = img_res.px_area_m2()
    if boundary_mask is not None:
        probs = probs.copy()
        probs[1:, ~boundary_mask] = 0.0
    feats = []
    next_id = 900000000
    counts = {name: 0 for name in CLASS_NAMES[1:]}
    clean_mask = np.zeros(probs.shape[1:], dtype=np.uint8)

    # Suppress lower-priority turf where high-priority targets (green/bunker/water/tee) are confident
    strong_green = probs[2] >= PROB_THRESH[2]
    strong_bunker = probs[4] >= PROB_THRESH[4]
    strong_water = probs[5] >= PROB_THRESH[5]
    strong_tee = (probs[3] >= PROB_THRESH[3]) & (~strong_green) & (~strong_bunker)

    class_masks = {
        1: (probs[1] >= PROB_THRESH[1]) & (~strong_green) & (~strong_bunker) & (~strong_water) & (~strong_tee),
        5: strong_water,
        4: strong_bunker & (~strong_water),
        3: strong_tee & (~strong_water),
        2: strong_green & (~strong_water),
    }

    for cls_id in (1, 5, 4, 3, 2):  # fairway, water, bunker, tee, green
        cls_name = CLASS_NAMES[cls_id]
        binary = class_masks[cls_id].astype(np.uint8) * 255
        k_sz = 3 if cls_id in (3, 4) else (7 if cls_id == 1 else 5)
        kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (k_sz, k_sz))
        binary = cv2.morphologyEx(binary, cv2.MORPH_OPEN, kernel)
        binary = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, kernel)

        raw_contours, _ = cv2.findContours(binary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        contours = []
        for cnt in raw_contours:
            if cls_id == 1 and cv2.contourArea(cnt) * px_area > MAX_SINGLE_FAIRWAY_M2:
                contours.extend(split_merged_fairway_contour(cnt, probs.shape[1:], px_area))
            else:
                contours.append(cnt)

        min_a, max_a = AREA_BOUNDS_M2[cls_id]
        eps_px = 1.5 if cls_id in (2, 3, 4) else 2.5

        for cnt in contours:
            area_m2 = cv2.contourArea(cnt) * px_area
            if area_m2 < min_a or area_m2 > max_a:
                continue
            approx = cv2.approxPolyDP(cnt, eps_px, True)
            if len(approx) < 3:
                continue
            cv2.fillPoly(clean_mask, [approx], cls_id)
            geom = []
            for pt in approx[:, 0, :]:
                lat, lon = img_res.px_to_ll(float(pt[0]), float(pt[1]))
                geom.append({"lat": round(lat, 7), "lon": round(lon, 7)})
            geom.append(geom[0])
            lats = [p["lat"] for p in geom]
            lons = [p["lon"] for p in geom]
            tags = {"natural": "water"} if cls_name == "water" else {"golf": cls_name}
            next_id += 1
            feats.append({
                "type": "way",
                "id": next_id,
                "tags": tags,
                "geometry": geom,
                "bounds": {"minlat": min(lats), "maxlat": max(lats), "minlon": min(lons), "maxlon": max(lons)},
            })
            counts[cls_name] += 1

    return feats, clean_mask, counts


def render_qa_overlay(img_res, clean_mask: np.ndarray, bundle: dict, out_path: str):
    """Save a crisp side-by-side satellite + AI segmentation + numbered holes QA image."""
    rgb = img_res.rgb
    h, w = rgb.shape[:2]

    # Blend translucent colored segmentation mask over satellite image
    overlay = rgb.astype(np.float32)
    for cls_id, col in CLASS_COLORS.items():
        if cls_id == 0:
            continue
        m = clean_mask == cls_id
        if m.any():
            alpha = 0.45 if cls_id == 1 else 0.62
            overlay[m] = overlay[m] * (1.0 - alpha) + np.array(col, dtype=np.float32) * alpha
    over_im = Image.fromarray(np.clip(overlay, 0, 255).astype(np.uint8))
    draw = ImageDraw.Draw(over_im)

    # Draw synthesized tee -> green hole lines and hole numbers
    for hole in bundle.get("course", {}).get("holes", []):
        tee = hole.get("tee")
        mid = hole.get("m")
        if tee and mid:
            tx, ty = img_res.ll_to_px(tee[0] / 1e6, tee[1] / 1e6)
            gx, gy = img_res.ll_to_px(mid[0] / 1e6, mid[1] / 1e6)
            draw.line([(tx, ty), (gx, gy)], fill=(255, 255, 255), width=2)
            draw.ellipse([tx - 4, ty - 4, tx + 4, ty + 4], fill=(220, 220, 220), outline=(0, 0, 0))
            draw.ellipse([gx - 9, gy - 9, gx + 9, gy + 9], fill=(235, 50, 50), outline=(255, 255, 255), width=2)
            draw.text((gx - 5, gy - 6), str(hole["n"]), fill=(255, 255, 255))

    # Resize to clean inspection width (~1600px side-by-side)
    max_panel = 820
    scale = min(1.0, max_panel / max(w, h))
    pw, ph = int(round(w * scale)), int(round(h * scale))
    left = Image.fromarray(rgb).resize((pw, ph), Image.Resampling.LANCZOS)
    right = over_im.resize((pw, ph), Image.Resampling.LANCZOS)

    canvas = Image.new("RGB", (pw * 2 + 12, ph + 44), (12, 18, 16))
    canvas.paste(left, (0, 44))
    canvas.paste(right, (pw + 12, 44))
    cd = ImageDraw.Draw(canvas)
    cname = bundle.get("course", {}).get("name", "Golf Course")
    nh = len(bundle.get("course", {}).get("holes", []))
    nm = len(bundle.get("maps", {}))
    cd.text((14, 14), f"{cname} — NAIP {img_res.captured_at} ({img_res.gsd_m}m/px)", fill=(220, 235, 225))
    cd.text((pw + 26, 14), f"AI Extracted: {nh} holes, {nm} vector maps  [Green=PutGreen, MedGreen=Fairway, Yellow=Bunker, White=Tee, Blue=Water]", fill=(120, 240, 150))
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    canvas.save(out_path, optimize=True)


def lookup_osm_course(osm_id: str) -> tuple:
    osm_type, osm_num = osm_id.split("/")
    prefix = "R" if osm_type == "relation" else "W"
    r = requests.get(
        "https://nominatim.openstreetmap.org/lookup",
        params={"osm_ids": f"{prefix}{osm_num}", "format": "geojson", "polygon_geojson": "1"},
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
        timeout=12,
    )
    r.raise_for_status()
    f0 = r.json()["features"][0]
    w0, s0, e0, n0 = f0["bbox"][:4]
    name = (f0.get("properties") or {}).get("name") or osm_id
    geom = f0.get("geometry")
    pad = 0.0006
    return name, (s0 - pad, w0 - pad, n0 + pad, e0 + pad), geom


def extract_bundle_in_memory(
    osm_id: str,
    name: str,
    bbox: tuple,
    boundary_geom: dict,
    model: GolfUNet,
    device: torch.device,
    gsd_m: float = 0.6,
    tta: bool = True,
) -> tuple:
    """Reusable core extraction pipeline for both local CLI and Modal serverless GPU."""
    router = ImageryRouter()
    t0 = time.monotonic()
    img_res = router.fetch(bbox, gsd_m=gsd_m, fetch_nir=False)
    fetch_ms = int((time.monotonic() - t0) * 1000)

    t1 = time.monotonic()
    probs = predict_tiled(model, img_res.rgb, device, tile_size=512, stride=384, tta=tta)
    infer_ms = int((time.monotonic() - t1) * 1000)

    t2 = time.monotonic()
    bmask = rasterize_boundary_mask(boundary_geom, img_res)
    feats, clean_mask, counts = vectorize_to_osm_features(probs, img_res, boundary_mask=bmask)

    s, w, n, e = bbox
    osm_type, osm_num = osm_id.split("/") if "/" in osm_id else ("way", "1")
    course_meta = {
        "type": osm_type,
        "id": int(osm_num) if osm_num.isdigit() else 1,
        "tags": {"name": name or osm_id},
        "bounds": {"minlat": s, "minlon": w, "maxlat": n, "maxlon": e},
    }
    bundle = CourseService.build_bundle(osm_id, course_meta, feats)
    bundle["course"]["src"] = f"OpenGolf AI ({img_res.provider} {img_res.captured_at})"
    bundle.setdefault("_meta", {})["hole_src"] = f"ai_{img_res.provider}"
    build_ms = int((time.monotonic() - t2) * 1000)
    stats = {
        "provider": img_res.provider,
        "item_id": img_res.item_id,
        "captured_at": img_res.captured_at,
        "shape": list(img_res.rgb.shape[:2]),
        "fetch_ms": fetch_ms,
        "infer_ms": infer_ms,
        "build_ms": build_ms,
        "counts": counts,
    }
    return bundle, img_res, clean_mask, stats


def extract_course_from_satellite(osm_id: str, bbox=None, name: str = "", ckpt_path: str = DEFAULT_CKPT, gsd_m: float = 0.6):
    t_total = time.monotonic()
    boundary_geom = None
    if bbox is None:
        name, bbox, boundary_geom = lookup_osm_course(osm_id)
    elif not name:
        name = osm_id

    print(f"[1/3] Loading GolfUNet & extracting {name!r} ({osm_id})...")
    device = select_device()
    model = load_model(ckpt_path, device)
    bundle, img_res, clean_mask, st = extract_bundle_in_memory(
        osm_id=osm_id,
        name=name,
        bbox=bbox,
        boundary_geom=boundary_geom,
        model=model,
        device=device,
        gsd_m=gsd_m,
        tta=True,
    )
    print(f"[2/3] provider={st['provider']} size={st['shape'][1]}x{st['shape'][0]} fetch={st['fetch_ms']}ms infer={st['infer_ms']}ms build={st['build_ms']}ms")
    print(f"      detected: {st['counts']}")
    print(f"      OpenGolf bundle: {len(bundle['course']['holes'])} holes, {len(bundle['maps'])} vector hole maps")

    os.makedirs(OUT_DIR, exist_ok=True)
    slug = osm_id.replace("/", "_")
    json_path = os.path.join(OUT_DIR, f"{slug}_bundle.json")
    qa_path = os.path.join(OUT_DIR, f"{slug}_overlay.png")
    with open(json_path, "w") as fh:
        json.dump(bundle, fh, separators=(",", ":"))
    render_qa_overlay(img_res, clean_mask, bundle, qa_path)
    print(f"[3/3] Saved OpenGolf JSON -> {json_path}")
    print(f"      Saved QA overlay    -> {qa_path}")
    print(f"Total end-to-end time: {time.monotonic() - t_total:.2f}s")
    return bundle, json_path, qa_path


def main():
    ap = argparse.ArgumentParser(description="Extract golf course maps from satellite imagery")
    ap.add_argument("--osm-id", default="way/300710013", help="OSM course ID (default: Holly Hills AL)")
    ap.add_argument("--bbox", help="Optional south,west,north,east override")
    ap.add_argument("--name", default="", help="Optional course name")
    ap.add_argument("--ckpt", default=DEFAULT_CKPT)
    ap.add_argument("--gsd", type=float, default=0.6)
    args = ap.parse_args()
    bbox = tuple(float(v) for v in args.bbox.split(",")) if args.bbox else None
    extract_course_from_satellite(args.osm_id, bbox=bbox, name=args.name, ckpt_path=args.ckpt, gsd_m=args.gsd)


if __name__ == "__main__":
    main()
