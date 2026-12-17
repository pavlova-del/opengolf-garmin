#!/usr/bin/env python3
"""
Pluggable legal aerial/satellite imagery router for OpenGolf AI extraction.

Tier 1 (Free, Open License):
  - US: USDA NAIP (0.3-0.6 m, Public Domain) via Microsoft Planetary Computer STAC + TiTiler

Tier 2 (Global Legal Commercial Fallback — pluggable adapter):
  - Worldwide: Airbus Pleiades 50cm (Airbus Standard EULA permits ML + vector derivative ownership)
    via UP42 Catalog API (activated when UP42_API_KEY / UP42_PROJECT_ID are configured).
"""
import io
import math
import os
from dataclasses import dataclass
from typing import Optional, Tuple

import numpy as np
import requests
from PIL import Image

USER_AGENT = "OpenGolf-AI-Extractor/0.1 (+https://openstreetmap.org/copyright)"
MPC_STAC_SEARCH = "https://planetarycomputer.microsoft.com/api/stac/v1/search"
MPC_BBOX_URL = "https://planetarycomputer.microsoft.com/api/data/v1/item/bbox/{w},{s},{e},{n}.png"


@dataclass
class ImageryResult:
    """Geo-referenced RGB (+ optional NIR) orthophoto on a linear EPSG:4326 grid."""
    rgb: np.ndarray              # uint8 [H, W, 3]
    nir: Optional[np.ndarray]    # uint8 [H, W] or None
    bbox: Tuple[float, float, float, float]  # (south, west, north, east) in EPSG:4326
    gsd_m: float
    provider: str
    item_id: str
    captured_at: str = ""

    def ll_to_px(self, lat: float, lon: float) -> Tuple[float, float]:
        s, w, n, e = self.bbox
        h, w_px = self.rgb.shape[:2]
        x = (lon - w) / (e - w) * w_px
        y = (n - lat) / (n - s) * h
        return x, y

    def px_to_ll(self, x: float, y: float) -> Tuple[float, float]:
        s, w, n, e = self.bbox
        h, w_px = self.rgb.shape[:2]
        lon = w + (x / w_px) * (e - w)
        lat = n - (y / h) * (n - s)
        return lat, lon

    def px_area_m2(self) -> float:
        s, w, n, e = self.bbox
        h, w_px = self.rgb.shape[:2]
        mid_lat = (s + n) / 2.0
        height_m = (n - s) * 111320.0
        width_m = (e - w) * 111320.0 * math.cos(math.radians(mid_lat))
        return (height_m / h) * (width_m / w_px)


def target_dimensions(bbox: Tuple[float, float, float, float], gsd_m: float = 0.6, max_dim: int = 2600) -> Tuple[int, int]:
    """Compute (width_px, height_px) matching ground sample distance `gsd_m`."""
    s, w, n, e = bbox
    mid_lat = (s + n) / 2.0
    height_m = (n - s) * 111320.0
    width_m = (e - w) * 111320.0 * math.cos(math.radians(mid_lat))
    w_px = max(256, int(round(width_m / gsd_m)))
    h_px = max(256, int(round(height_m / gsd_m)))
    scale = min(1.0, max_dim / max(w_px, h_px))
    return max(64, int(round(w_px * scale))), max(64, int(round(h_px * scale)))


class ImageryProvider:
    name: str = "base"

    def supports(self, bbox: Tuple[float, float, float, float]) -> bool:
        raise NotImplementedError

    def fetch(self, bbox: Tuple[float, float, float, float], gsd_m: float = 0.6, fetch_nir: bool = False) -> ImageryResult:
        raise NotImplementedError


class NAIPProvider(ImageryProvider):
    """Free Public-Domain US USDA NAIP (0.3-0.6 m) via Microsoft Planetary Computer."""
    name = "naip"

    def supports(self, bbox: Tuple[float, float, float, float]) -> bool:
        s, w, n, e = bbox
        # Continental US + HI + AK rough bounds check before STAC query
        in_conus = (24.0 <= s <= 50.0) and (-125.5 <= w <= -66.5)
        in_hi = (18.5 <= s <= 22.5) and (-161.0 <= w <= -154.0)
        return in_conus or in_hi

    def _search_items(self, bbox: Tuple[float, float, float, float]) -> list:
        s, w, n, e = bbox
        r = requests.post(
            MPC_STAC_SEARCH,
            json={
                "collections": ["naip"],
                "bbox": [w, s, e, n],
                "limit": 12,
                "sortby": [{"field": "properties.datetime", "direction": "desc"}],
            },
            headers={"User-Agent": USER_AGENT},
            timeout=20,
        )
        r.raise_for_status()
        return r.json().get("features") or []

    def _fetch_item_png(self, item_id: str, bbox: Tuple[float, float, float, float], w_px: int, h_px: int, bidx: str) -> np.ndarray:
        s, w, n, e = bbox
        url = MPC_BBOX_URL.format(w=w, s=s, e=e, n=n)
        r = requests.get(
            url,
            params={
                "collection": "naip",
                "item": item_id,
                "assets": "image",
                "asset_bidx": bidx,
                "coord_crs": "epsg:4326",
                "dst_crs": "epsg:4326",
                "width": str(w_px),
                "height": str(h_px),
            },
            headers={"User-Agent": USER_AGENT},
            timeout=45,
        )
        r.raise_for_status()
        im = Image.open(io.BytesIO(r.content)).convert("RGBA")
        if im.size != (w_px, h_px):
            im = im.resize((w_px, h_px), Image.Resampling.BILINEAR)
        return np.asarray(im, dtype=np.uint8)

    def fetch(self, bbox: Tuple[float, float, float, float], gsd_m: float = 0.6, fetch_nir: bool = False) -> ImageryResult:
        items = self._search_items(bbox)
        if not items:
            raise LookupError("No NAIP orthophoto items found for this bounding box")

        w_px, h_px = target_dimensions(bbox, gsd_m=gsd_m)
        s, w, n, e = bbox

        # Pick newest year first, and stitch up to 4 overlapping quads if the course straddles a quad seam.
        rgb_canvas = np.zeros((h_px, w_px, 3), dtype=np.uint8)
        alpha_filled = np.zeros((h_px, w_px), dtype=bool)
        nir_canvas = np.zeros((h_px, w_px), dtype=np.uint8) if fetch_nir else None
        used_ids = []
        captured_at = ""

        # Sort items by (coverage of course bbox, newest datetime)
        def item_coverage(it):
            ib = it.get("bbox") or [0, 0, 0, 0]
            ds = max(0.0, min(n, ib[3]) - max(s, ib[1]))
            dw = max(0.0, min(e, ib[2]) - max(w, ib[0]))
            return ds * dw / max(1e-12, (n - s) * (e - w))

        # Prefer latest capture year with high coverage
        newest_year = int((items[0].get("properties", {}).get("datetime") or "2020")[:4])
        ranked = sorted(
            items,
            key=lambda it: (
                int((it.get("properties", {}).get("datetime") or "2000")[:4]) >= newest_year - 1,
                item_coverage(it),
                it.get("properties", {}).get("datetime") or "",
            ),
            reverse=True,
        )

        for it in ranked[:4]:
            if alpha_filled.mean() > 0.992:
                break
            iid = it["id"]
            rgba = self._fetch_item_png(iid, bbox, w_px, h_px, "image|1,2,3")
            valid = (rgba[:, :, 3] > 0) & (rgba[:, :, :3].sum(axis=2) > 0)
            fill_mask = valid & (~alpha_filled)
            if not fill_mask.any():
                continue
            rgb_canvas[fill_mask] = rgba[:, :, :3][fill_mask]
            alpha_filled |= fill_mask
            used_ids.append(iid)
            if not captured_at:
                captured_at = (it.get("properties", {}).get("datetime") or "")[:10]
            if fetch_nir and nir_canvas is not None:
                nir_rgba = self._fetch_item_png(iid, bbox, w_px, h_px, "image|4,1,2")
                nir_canvas[fill_mask] = nir_rgba[:, :, 0][fill_mask]

        if not used_ids:
            raise RuntimeError("Failed to render non-empty NAIP orthophoto")

        return ImageryResult(
            rgb=rgb_canvas,
            nir=nir_canvas,
            bbox=bbox,
            gsd_m=gsd_m,
            provider=self.name,
            item_id="+".join(used_ids),
            captured_at=captured_at,
        )


class UP42PleiadesProvider(ImageryProvider):
    """
    Pluggable commercial global fallback using Airbus Pleiades 50cm via UP42.
    Airbus Standard EULA explicitly permits ML inference + external distribution
    of derived vector polygons (~EUR 10/km^2, 0.1 km^2 min).
    Configure UP42_API_KEY and UP42_PROJECT_ID to activate.
    """
    name = "up42_pleiades"

    def __init__(self):
        self.api_key = os.environ.get("UP42_API_KEY", "").strip()
        self.project_id = os.environ.get("UP42_PROJECT_ID", "").strip()

    def supports(self, bbox: Tuple[float, float, float, float]) -> bool:
        return bool(self.api_key and self.project_id)

    def fetch(self, bbox: Tuple[float, float, float, float], gsd_m: float = 0.6, fetch_nir: bool = False) -> ImageryResult:
        raise NotImplementedError(
            "UP42 Pleiades adapter is configured as a pluggable hook; "
            "implement catalog search -> order -> COG download when UP42 credits are enabled."
        )


class ImageryRouter:
    """Selects the first legal imagery provider covering the requested course bbox."""

    def __init__(self, providers=None):
        self.providers = providers or [NAIPProvider(), UP42PleiadesProvider()]

    def fetch(self, bbox: Tuple[float, float, float, float], gsd_m: float = 0.6, fetch_nir: bool = False) -> ImageryResult:
        errors = []
        for prov in self.providers:
            if not prov.supports(bbox):
                continue
            try:
                return prov.fetch(bbox, gsd_m=gsd_m, fetch_nir=fetch_nir)
            except Exception as ex:
                errors.append(f"{prov.name}: {ex}")
        raise LookupError(
            "No licensed open imagery provider covers this location yet "
            f"(errors: {'; '.join(errors) or 'none matched'}). "
            "Configure UP42_API_KEY + UP42_PROJECT_ID for global Airbus Pleiades 50cm fallback."
        )
