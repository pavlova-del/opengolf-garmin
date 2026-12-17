#!/usr/bin/env python3
"""
Automated OSM x NAIP training dataset builder for OpenGolf AI extraction.

Discovers well-mapped US golf courses across diverse climates/biomes, verifies
complete OSM feature coverage (greens + fairways + tees + bunkers), downloads
aligned 0.6 m/px NAIP orthophotos, and rasterizes 6-class segmentation masks:
  0: background
  1: fairway
  2: green
  3: tee
  4: bunker
  5: water
"""
import argparse
import json
import os
import sys
import time

import cv2
import numpy as np
from PIL import Image

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import extract_course
from server.app import CourseService
from ai_extractor.imagery import NAIPProvider

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")

# Diverse US metro/golf hubs to mine well-mapped OSM courses from (lush Southeast,
# coastal/dry California, arid Southwest, Midwest, Northeast).
SEED_AREAS = [
    ("alabama_mobile", 30.60, -87.88),     # Near Holly Hills / Gulf Coast turf
    ("florida_tampa", 28.05, -82.45),      # Southern Bermuda grass + water hazards
    ("florida_orlando", 28.45, -81.45),    # Resort / lake fairways
    ("georgia_atlanta", 33.90, -84.35),    # Southeast pine & Bermuda fairways
    ("sc_myrtle", 33.72, -78.90),          # Coastal South Carolina
    ("nc_pinehurst", 35.19, -79.47),       # Sandhills / Carolina pines
    ("texas_austin", 30.30, -97.80),       # Texas Hill Country / dry rough
    ("texas_dallas", 32.90, -96.85),       # Southern Plains Bermuda
    ("california_monterey", 36.57, -121.95),  # Coastal California
    ("california_sandiego", 32.92, -117.18),  # Southern California dry canyons
    ("arizona_scottsdale", 33.62, -111.90),   # Desert / dry rough contrast
    ("colorado_denver", 39.65, -104.95),      # High plains / semi-arid
    ("oregon_portland", 45.45, -122.75),      # Pacific Northwest tree-lined
    ("illinois_chicago", 42.08, -87.85),      # Cool-season bentgrass / Midwest
    ("ohio_columbus", 40.05, -83.05),         # Parkland Midwest
    ("ny_longisland", 40.75, -73.45),         # Northeast / Bethpage region
]

# Z-order for rasterization: later classes overwrite earlier ones so small
# high-value targets (greens, tees, bunkers) stay sharp even if overlapping fairways.
CLASS_DRAW_ORDER = [
    ("fairway", 1),
    ("water", 5),
    ("bunker", 4),
    ("tee", 3),
    ("green", 2),
]


def rasterize_osm_mask(feats: list, img_res) -> tuple:
    """Rasterize OSM golf features into a uint8 [H, W] mask aligned to `img_res`."""
    h, w = img_res.rgb.shape[:2]
    mask = np.zeros((h, w), dtype=np.uint8)
    counts = {k: 0 for k, _ in CLASS_DRAW_ORDER}

    by_kind = {k: [] for k, _ in CLASS_DRAW_ORDER}
    for f in feats:
        t = f.get("tags") or {}
        g = t.get("golf")
        if g in ("fairway", "green", "tee", "bunker"):
            by_kind[g].append(f)
        elif g in ("water_hazard", "lateral_water_hazard") or ("golf" not in t and t.get("natural") == "water"):
            by_kind["water"].append(f)

    for kind, cls_id in CLASS_DRAW_ORDER:
        for f in by_kind[kind]:
            rings = extract_course.rings_ll(f)
            if not rings:
                continue
            drew = False
            for r in rings:
                if len(r) < 3:
                    continue
                pts = np.array([img_res.ll_to_px(lat, lon) for lat, lon in r], dtype=np.int32)
                cv2.fillPoly(mask, [pts], cls_id)
                drew = True
            if drew:
                counts[kind] += 1
    return mask, counts


def build_dataset(max_courses: int = 16, gsd_m: float = 0.6, exclude_ids=None):
    os.makedirs(DATA_DIR, exist_ok=True)
    exclude_ids = set(exclude_ids or [])
    svc = CourseService(cache_dir=os.path.join(DATA_DIR, "_osm_cache"))
    naip = NAIPProvider()

    manifest_path = os.path.join(DATA_DIR, "manifest.json")
    manifest = json.load(open(manifest_path)) if os.path.exists(manifest_path) else []
    done_ids = {m["id"] for m in manifest}
    print(f"Existing dataset courses: {len(manifest)}")

    per_region_cap = max(2, (max_courses + len(SEED_AREAS) - 1) // len(SEED_AREAS))

    for region, lat, lon in SEED_AREAS:
        if len(manifest) >= max_courses:
            break
        region_have = sum(1 for m in manifest if m.get("region") == region)
        if region_have >= per_region_cap:
            continue

        print(f"\n[{region}] Searching nearby courses...")
        try:
            nearby = svc.find_nearby(lat, lon, radius_m=30000).get("courses", [])
        except Exception as ex:
            print(f"  nearby failed: {ex}")
            continue

        for item in nearby:
            if len(manifest) >= max_courses or region_have >= per_region_cap:
                break
            cid = item["id"]
            if cid in done_ids or cid in exclude_ids:
                continue
            osm_type, osm_num = cid.split("/")
            try:
                course, feats = svc._fetch_osm_course(osm_type, osm_num)
            except Exception as ex:
                print(f"  skip {cid} ({item['name']}): fetch error {ex}")
                continue

            # Require reasonably complete OSM mapping so background pixels aren't full of unmapped greens/fairways.
            n_g = sum(1 for f in feats if f.get("tags", {}).get("golf") == "green")
            n_f = sum(1 for f in feats if f.get("tags", {}).get("golf") == "fairway")
            n_t = sum(1 for f in feats if f.get("tags", {}).get("golf") == "tee")
            n_b = sum(1 for f in feats if f.get("tags", {}).get("golf") == "bunker")
            if n_g < 9 or n_f < 6 or (n_t < 6 and n_b < 6):
                continue

            b = course["bounds"]
            # Skip gigantic multi-course resorts (> 3 km across) to keep tile resolution sharp.
            if (b["maxlat"] - b["minlat"]) > 0.028 or (b["maxlon"] - b["minlon"]) > 0.032:
                continue

            pad = 0.0005
            bbox = (b["minlat"] - pad, b["minlon"] - pad, b["maxlat"] + pad, b["maxlon"] + pad)
            try:
                t0 = time.monotonic()
                img_res = naip.fetch(bbox, gsd_m=gsd_m, fetch_nir=False)
                ms = int((time.monotonic() - t0) * 1000)
            except Exception as ex:
                print(f"  skip {cid}: NAIP error {ex}")
                continue

            mask, counts = rasterize_osm_mask(feats, img_res)
            fg_frac = float((mask > 0).mean())
            if fg_frac < 0.05:
                continue

            slug = cid.replace("/", "_")
            rgb_path = os.path.join(DATA_DIR, f"{slug}_rgb.png")
            mask_path = os.path.join(DATA_DIR, f"{slug}_mask.png")
            Image.fromarray(img_res.rgb).save(rgb_path, optimize=True)
            Image.fromarray(mask).save(mask_path, optimize=True)

            rec = {
                "id": cid,
                "slug": slug,
                "name": item["name"],
                "region": region,
                "bbox": list(bbox),
                "shape": list(img_res.rgb.shape[:2]),
                "gsd_m": gsd_m,
                "captured_at": img_res.captured_at,
                "counts": counts,
                "fg_frac": round(fg_frac, 4),
            }
            manifest.append(rec)
            done_ids.add(cid)
            region_have += 1
            with open(manifest_path, "w") as fh:
                json.dump(manifest, fh, indent=2)
            print(
                f"  + [{len(manifest)}/{max_courses}] {cid} {item['name']!r} "
                f"{img_res.rgb.shape[1]}x{img_res.rgb.shape[0]} ({ms}ms) "
                f"g={counts['green']} f={counts['fairway']} t={counts['tee']} b={counts['bunker']} w={counts['water']}"
            )

    print(f"\nDataset ready: {len(manifest)} courses saved in {DATA_DIR}")


def main():
    ap = argparse.ArgumentParser(description="Build OSM x NAIP golf segmentation dataset")
    ap.add_argument("--max-courses", type=int, default=16)
    ap.add_argument("--gsd", type=float, default=0.6)
    args = ap.parse_args()
    build_dataset(max_courses=args.max_courses, gsd_m=args.gsd, exclude_ids={"way/300710013"})


if __name__ == "__main__":
    main()
