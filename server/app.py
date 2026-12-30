#!/usr/bin/env python3
"""
OpenGolf Course API Server

Serves compact, watch-ready golf course metadata and per-hole vector maps for
any golf course in the world mapped on OpenStreetMap.

Endpoints:
  GET /health
  GET /v1/nearby?lat=<deg>&lon=<deg>&radius=<m>
  GET /v1/search?q=<name>
  GET /v1/course?id=<way|relation>/<osm_id>
  GET /v1/hole?id=<way|relation>/<osm_id>&n=<hole_number>
  GET /v1/ping?app=<app>&id=<random_id>&v=<version>&m=<part_number>  (anonymous daily user count)

Run locally:
  python3 server/app.py --port 8080

Production (WSGI):
  gunicorn -w 4 -b 0.0.0.0:8080 server.app:wsgi_app
"""
import argparse
import atexit
import copy
import hashlib
import json
import math
import os
import re
import sys
import tempfile
import threading
import time
from collections import defaultdict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import requests

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import extract_course  # noqa: E402
from server import drawn, paid_courses  # noqa: E402
from server.garmin_models import MODEL_NAMES  # noqa: E402
from server.stats_store import (  # noqa: E402
    empty_raw_stats,
    format_stats_snapshot,
    is_empty_delta,
    merge_stats_delta,
    parse_ping,
    record_event_into,
)

SERVICE_VERSION = "3.2.5"
OSM_ID_RE = re.compile(r"^(way|relation)/(\d{1,12})$")
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
OVERPASS_MIRRORS = [
    "https://overpass-api.de/api/interpreter",
    "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
    "https://overpass.kumi.systems/api/interpreter",
]
USER_AGENT = f"OpenGolf-API/{SERVICE_VERSION} (+https://openstreetmap.org/copyright)"

CACHE_DIR = os.environ.get("OPENGOLF_CACHE_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "cache"))
COURSE_TTL_S = int(os.environ.get("OPENGOLF_COURSE_TTL_S", str(7 * 86400)))
QUERY_TTL_S = int(os.environ.get("OPENGOLF_QUERY_TTL_S", "600"))
RATE_LIMIT_PER_MIN = int(os.environ.get("OPENGOLF_RATE_LIMIT", "120"))
STATS_TOKEN = os.environ.get("OPENGOLF_STATS_TOKEN", "").strip()
AI_EXTRACTOR_URL = os.environ.get("OPENGOLF_AI_URL", "").strip()
AI_EXTRACTOR_TOKEN = os.environ.get("OPENGOLF_AI_TOKEN", "").strip()
STATS_SYNC_URL = os.environ.get("OPENGOLF_STATS_SYNC_URL", "").strip()
if not STATS_SYNC_URL and "golfextractorservice-extract" in AI_EXTRACTOR_URL:
    STATS_SYNC_URL = AI_EXTRACTOR_URL.replace("golfextractorservice-extract", "statsservice-sync")
STATS_SYNC_TOKEN = os.environ.get("OPENGOLF_STATS_SYNC_TOKEN", "").strip() or AI_EXTRACTOR_TOKEN


def classify_client(user_agent: str) -> str:
    """Map raw User-Agent to a coarse, privacy-safe client family."""
    ua = (user_agent or "").lower()
    if not ua:
        return "unknown"
    if "garmin" in ua or "connectiq" in ua or "gcm" in ua:
        if "iphone" in ua or "ios" in ua or "cfnetwork" in ua or "darwin" in ua:
            return "garmin_ios"
        if "android" in ua or "okhttp" in ua or "dalvik" in ua:
            return "garmin_android"
        return "garmin"
    if "cfnetwork" in ua or "darwin" in ua or "iphone" in ua:
        return "ios"
    if "android" in ua or "okhttp" in ua or "dalvik" in ua:
        return "android"
    if "curl" in ua or "python" in ua or "httpie" in ua:
        return "script"
    if "mozilla" in ua or "safari" in ua or "chrome" in ua:
        return "browser"
    return "other"


class StatsCollector:
    """Thread-safe operational telemetry with optional persistent Modal Volume sync.

    No IPs or GPS coordinates are stored. App user counts use a random ID made up by the watch app.
    """

    def __init__(self, sync_url: str = "", sync_token: str = "", flush_interval_s: float = 25.0):
        self._lock = threading.Lock()
        self._flush_lock = threading.Lock()
        self._started = time.time()
        self._sync_url = (sync_url or "").strip()
        self._sync_token = (sync_token or "").strip()
        self._flush_interval_s = flush_interval_s
        self._persisted = empty_raw_stats(self._started)
        self._pending = empty_raw_stats(self._started)
        self._hydrated = not bool(self._sync_url)
        self._timer = None

    def record(self, path: str, status: int, elapsed_ms: int, client_family: str, diag: dict, payload: dict):
        if path in ("/", "/health", "/v1/stats"):
            return
        schedule_timer = False
        with self._lock:
            record_event_into(self._pending, path, status, elapsed_ms, client_family, diag, payload)
            if self._sync_url and self._timer is None:
                self._timer = threading.Timer(self._flush_interval_s, self._timer_flush)
                self._timer.daemon = True
                schedule_timer = True
                timer = self._timer
        if schedule_timer:
            timer.start()

    def _timer_flush(self):
        with self._lock:
            self._timer = None
        self.flush(timeout_s=10.0)

    def flush(self, timeout_s: float = 10.0) -> bool:
        """Atomically send pending delta to Modal StatsService and update persisted snapshot."""
        if not self._sync_url:
            return False
        with self._flush_lock:
            with self._lock:
                has_pending = not is_empty_delta(self._pending)
                if not has_pending and self._hydrated:
                    return True
                batch = self._pending
                self._pending = empty_raw_stats()

            headers = {"User-Agent": USER_AGENT, "Content-Type": "application/json"}
            if self._sync_token:
                headers["Authorization"] = f"Bearer {self._sync_token}"
            try:
                r = requests.post(
                    self._sync_url,
                    json={"delta": batch if has_pending else None},
                    headers=headers,
                    timeout=timeout_s,
                )
                if r.status_code == 200:
                    data = r.json()
                    if isinstance(data, dict) and "endpoints" in data:
                        with self._lock:
                            self._persisted = data
                            self._hydrated = True
                        return True
            except (requests.RequestException, ValueError):
                pass

            # Put unsent batch back into _pending so no stats are ever dropped on transient errors.
            if has_pending:
                with self._lock:
                    merge_stats_delta(self._pending, batch)
            return False

    def snapshot(self) -> dict:
        if self._sync_url:
            with self._lock:
                need_sync = (not self._hydrated) or (not is_empty_delta(self._pending))
            if need_sync:
                self.flush(timeout_s=12.0)
        with self._lock:
            combined = copy.deepcopy(self._persisted)
            if not is_empty_delta(self._pending):
                merge_stats_delta(combined, self._pending)
            return format_stats_snapshot(
                combined,
                service_version=SERVICE_VERSION,
                started_ts=self._started,
                persistent=bool(self._sync_url),
                synced=self._hydrated and is_empty_delta(self._pending),
                model_names=MODEL_NAMES,
            )


def overpass_fast(query: str, timeout_s: int = 18) -> list:
    """Query Overpass mirrors with a bounded per-mirror timeout for fast failover."""
    last_err = None
    for url in OVERPASS_MIRRORS:
        try:
            r = requests.post(
                url,
                data={"data": query},
                headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                timeout=timeout_s,
            )
            r.raise_for_status()
            data = r.json()
            if isinstance(data, dict) and "elements" in data:
                return data["elements"]
            last_err = ValueError("Unexpected Overpass JSON shape")
        except (requests.RequestException, ValueError) as ex:
            last_err = ex
    raise RuntimeError(f"All Overpass mirrors failed: {last_err}")


class RateLimiter:
    def __init__(self, max_per_minute: int):
        self.max_per_minute = max_per_minute
        self._hits = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        if self.max_per_minute <= 0:
            return True
        now = time.monotonic()
        cutoff = now - 60.0
        with self._lock:
            q = self._hits[key]
            while q and q[0] < cutoff:
                q.popleft()
            if len(q) >= self.max_per_minute:
                return False
            q.append(now)
            return True


class TTLCache:
    def __init__(self, max_items: int = 512):
        self._max = max_items
        self._data = {}
        self._lock = threading.Lock()

    def get(self, key: str):
        now = time.monotonic()
        with self._lock:
            item = self._data.get(key)
            if item and item[0] > now:
                return item[1]
            self._data.pop(key, None)
            return None

    def set(self, key: str, value, ttl_s: int):
        with self._lock:
            if len(self._data) >= self._max:
                oldest = min(self._data, key=lambda k: self._data[k][0])
                self._data.pop(oldest, None)
            self._data[key] = (time.monotonic() + ttl_s, value)


class CourseService:
    def __init__(
        self,
        cache_dir: str = CACHE_DIR,
        course_ttl_s: int = COURSE_TTL_S,
        ai_url: str = None,
        ai_token: str = None,
        paid: paid_courses.PaidCourses = None,
    ):
        self.cache_dir = cache_dir
        self.course_ttl_s = course_ttl_s
        self.ai_url = AI_EXTRACTOR_URL if ai_url is None else ai_url.strip()
        self.ai_token = AI_EXTRACTOR_TOKEN if ai_token is None else ai_token.strip()
        self.paid = paid
        self.paid_limit = paid_courses.PersonLimit()
        self.query_cache = TTLCache()
        self._build_locks = defaultdict(threading.Lock)
        self._locks_guard = threading.Lock()
        os.makedirs(self.cache_dir, exist_ok=True)

    def _course_cache_path(self, osm_id: str) -> str:
        safe = hashlib.sha256(osm_id.encode("utf-8")).hexdigest()[:24]
        return os.path.join(self.cache_dir, f"{safe}.json")

    def _read_disk_cache(self, osm_id: str):
        path = self._course_cache_path(osm_id)
        try:
            st = os.stat(path)
            if time.time() - st.st_mtime > self.course_ttl_s:
                return None
            with open(path, "r", encoding="utf-8") as fh:
                return json.load(fh)
        except OSError:
            return None

    def _write_disk_cache(self, osm_id: str, bundle: dict, ttl_s: int = None):
        path = self._course_cache_path(osm_id)
        os.makedirs(self.cache_dir, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.cache_dir, prefix=".tmp_", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(bundle, fh, separators=(",", ":"))
            if ttl_s is not None:
                aged = time.time() - max(0, self.course_ttl_s - ttl_s)
                os.utime(tmp, (aged, aged))
            os.replace(tmp, path)
        except Exception:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def find_nearby(self, lat: float, lon: float, radius_m: int = 50000, diag: dict = None) -> dict:
        # Always search at least 50 km so older watches passing radius=30000 also find rural courses.
        radius_m = max(50000, min(100000, int(radius_m)))
        key = f"nearby:{lat:.2f}:{lon:.2f}:{radius_m // 1000}"
        cached = self.query_cache.get(key)
        if cached is not None:
            if diag is not None:
                diag["cache"] = "hit"
                if cached.get("courses"):
                    diag["top"] = cached["courses"][0].get("name", "")
            return cached

        if diag is not None:
            diag["cache"] = "miss"
        courses = []
        seen = set()
        r_km = radius_m / 1000.0
        dlat = r_km / 111.0
        dlon = r_km / (111.0 * max(0.1, math.cos(math.radians(lat))))
        s_b, w_b, n_b, e_b = lat - dlat, lon - dlon, lat + dlat, lon + dlon

        # 1. Fast multilingual Nominatim bounded viewbox lookup (~1s vs Overpass slow around: scans).
        nominatim_ok = False
        vb = f"{w_b:.4f},{n_b:.4f},{e_b:.4f},{s_b:.4f}"
        for nom_q in ("[leisure=golf_course]", "golf course"):
            if courses:
                break
            try:
                r = requests.get(
                    NOMINATIM_URL,
                    params={"q": nom_q, "format": "geojson", "viewbox": vb, "bounded": "1", "limit": "40"},
                    headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                    timeout=8,
                )
                r.raise_for_status()
                nominatim_ok = True
                for f in r.json().get("features", []):
                    props = f.get("properties") or {}
                    bbox = f.get("bbox") or []
                    osm_type = props.get("osm_type")
                    osm_id_num = props.get("osm_id")
                    if osm_type not in ("way", "relation") or not osm_id_num or len(bbox) < 4:
                        continue
                    osm_id = f"{osm_type}/{osm_id_num}"
                    if osm_id in seen:
                        continue
                    if props.get("type") != "golf_course" and props.get("category") != "leisure":
                        continue
                    name = (props.get("name") or "").strip()
                    if not name:
                        continue
                    seen.add(osm_id)
                    w0, s0, e0, n0 = bbox[:4]
                    dist_m = round(haversine_m(lat, lon, (s0 + n0) / 2.0, (w0 + e0) / 2.0))
                    if dist_m <= radius_m * 1.25:
                        courses.append({
                            "id": osm_id,
                            "name": name,
                            "dist": dist_m,
                            "bbox": [s0, w0, n0, e0],
                        })
                if courses and diag is not None:
                    diag["src"] = "nominatim"
            except (requests.RequestException, ValueError):
                pass

        # 2. Fallback to Overpass spatial bbox query if Nominatim failed or returned nothing.
        if not courses:
            q = (
                f"[out:json][timeout:8];"
                f'(way["leisure"="golf_course"]({s_b:.4f},{w_b:.4f},{n_b:.4f},{e_b:.4f});'
                f'relation["leisure"="golf_course"]({s_b:.4f},{w_b:.4f},{n_b:.4f},{e_b:.4f}););'
                f"out tags bb 25;"
            )
            try:
                elements = overpass_fast(q, timeout_s=8)
                if diag is not None:
                    diag["src"] = "overpass"
                for el in elements:
                    osm_id = f"{el.get('type')}/{el.get('id')}"
                    if osm_id in seen or not OSM_ID_RE.match(osm_id):
                        continue
                    name = (el.get("tags", {}).get("name") or "").strip()
                    bounds = el.get("bounds")
                    if not name or not bounds:
                        continue
                    seen.add(osm_id)
                    clat = (bounds["minlat"] + bounds["maxlat"]) / 2.0
                    clon = (bounds["minlon"] + bounds["maxlon"]) / 2.0
                    dist_m = round(haversine_m(lat, lon, clat, clon))
                    if dist_m <= radius_m * 1.25:
                        courses.append({
                            "id": osm_id,
                            "name": name,
                            "dist": dist_m,
                            "bbox": [bounds["minlat"], bounds["minlon"], bounds["maxlat"], bounds["maxlon"]],
                        })
            except RuntimeError:
                if not nominatim_ok:
                    raise
                if diag is not None:
                    diag["src"] = "nominatim_empty"

        courses = self._dedupe_courses(courses)
        courses.sort(key=lambda c: c["dist"])
        if courses and diag is not None:
            diag["top"] = courses[0]["name"]
        result = {"courses": courses[:20], "src": "OpenStreetMap contributors (ODbL)"}
        self.query_cache.set(key, result, QUERY_TTL_S)
        return result

    @staticmethod
    def _dedupe_courses(items: list) -> list:
        """Merge overlapping OSM duplicate course entries (e.g. empty sub-way inside full relation)."""
        def box_area(b):
            return max(0.0, (b[2] - b[0])) * max(0.0, (b[3] - b[1]))

        def overlap_ratio(b1, b2):
            ds = min(b1[2], b2[2]) - max(b1[0], b2[0])
            dw = min(b1[3], b2[3]) - max(b1[1], b2[1])
            if ds <= 0.0 or dw <= 0.0:
                return 0.0
            inter = ds * dw
            min_a = min(box_area(b1), box_area(b2))
            return (inter / min_a) if min_a > 0.0 else 0.0

        def name_tokens(name: str) -> set:
            stop = {"golf", "course", "club", "country", "links", "municipal", "the", "of", "and", "gc", "cc"}
            words = re.findall(r"[a-z0-9]+", (name or "").lower())
            return {w for w in words if len(w) >= 3 and w not in stop}

        def quality_score(it):
            area = box_area(it["bbox"])
            is_rel = 1 if str(it.get("id", "")).startswith("relation/") else 0
            # Prefer significantly larger course polygons; break close ties in favour of relations.
            return (area * (1.35 if is_rel else 1.0), is_rel)

        kept = []
        for item in items:
            b = item.get("bbox")
            if not b or len(b) < 4:
                kept.append(item)
                continue
            toks = name_tokens(item.get("name", ""))
            merged = False
            for idx, existing in enumerate(kept):
                eb = existing.get("bbox")
                if not eb or len(eb) < 4:
                    continue
                ratio = overlap_ratio(b, eb)
                if ratio <= 0.0:
                    continue
                etoks = name_tokens(existing.get("name", ""))
                same_name = bool(toks and etoks and (toks & etoks))
                if ratio >= 0.70 or (ratio >= 0.25 and same_name):
                    if quality_score(item) > quality_score(existing):
                        # Preserve shortest distance if present.
                        if "dist" in existing and "dist" in item:
                            item = dict(item)
                            item["dist"] = min(item["dist"], existing["dist"])
                        kept[idx] = item
                    elif "dist" in existing and "dist" in item:
                        existing["dist"] = min(existing["dist"], item["dist"])
                    merged = True
                    break
            if not merged:
                kept.append(item)
        return kept

    @staticmethod
    def _search_candidates(query: str) -> list:
        """Build ordered Nominatim query strings from most specific to relaxed."""
        q = re.sub(r"\s+", " ", query.strip())[:100]
        cands = []

        def add(s: str):
            s = re.sub(r"\s+", " ", s).strip(" ,")
            if len(s) >= 2 and s.lower() not in (c.lower() for c in cands):
                cands.append(s)

        # Don't duplicate "golf" if the user already included it (Nominatim rejects "Golf Course golf").
        has_golf = bool(re.search(r"\bgolf\b", q, re.I))
        add(q if has_golf else f"{q} golf")

        # Strip trailing comma/street numbers (e.g. "TimberCreek Golf Club, 9650") and split CamelCase.
        base = re.sub(r"\s*,.*$", "", q).strip()
        spaced = re.sub(r"([a-z])([A-Z])", r"\1 \2", base)
        if spaced != q:
            add(spaced if re.search(r"\bgolf\b", spaced, re.I) else f"{spaced} golf")

        # Relax common suffix words ("municipal", "country club", etc.) as a last resort.
        relaxed = re.sub(r"\b(municipal|country|club|course|links|resort|public|gc|cc)\b", " ", spaced, flags=re.I)
        relaxed = re.sub(r"\s+", " ", relaxed).strip()
        if len(relaxed) >= 3:
            add(relaxed if re.search(r"\bgolf\b", relaxed, re.I) else f"{relaxed} golf")
        return cands

    def search_courses(self, query: str, diag: dict = None) -> dict:
        q = query.strip()[:100]
        key = f"search:{q.lower()}"
        cached = self.query_cache.get(key)
        if cached is not None:
            if diag is not None:
                diag["cache"] = "hit"
            return cached

        if diag is not None:
            diag["cache"] = "miss"
        feats = []
        matched_q = ""
        for cand in self._search_candidates(q):
            r = requests.get(
                NOMINATIM_URL,
                params={"q": cand, "format": "geojson", "limit": "12"},
                headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                timeout=15,
            )
            r.raise_for_status()
            feats = r.json().get("features", [])
            if feats:
                matched_q = cand
                break
        golf_items, other_items, seen = [], [], set()
        for f in feats:
            props = f.get("properties") or {}
            bbox = f.get("bbox") or []
            osm_type = props.get("osm_type")
            osm_id_num = props.get("osm_id")
            if osm_type not in ("way", "relation") or not osm_id_num or len(bbox) < 4:
                continue
            osm_id = f"{osm_type}/{osm_id_num}"
            if osm_id in seen:
                continue
            seen.add(osm_id)
            name = (props.get("name") or "").strip()
            display = (props.get("display_name") or "").strip()
            title = name or display.split(",")[0]
            area = ", ".join(p.strip() for p in display.split(",")[1:3]) if "," in display else ""
            item = {
                "id": osm_id,
                "name": title,
                "area": area[:32],
                "bbox": [bbox[1], bbox[0], bbox[3], bbox[2]],
            }
            if props.get("type") == "golf_course" or props.get("category") == "leisure":
                golf_items.append(item)
            else:
                other_items.append(item)
        golf_items = self._dedupe_courses(golf_items)
        other_items = self._dedupe_courses(other_items)
        if diag is not None:
            if matched_q and matched_q.lower() != q.lower():
                diag["matched_q"] = matched_q
            diag["golf_hits"] = len(golf_items)
        result = {"courses": (golf_items or other_items)[:15], "src": "OpenStreetMap contributors (ODbL)"}
        self.query_cache.set(key, result, QUERY_TTL_S * 6)
        return result

    def get_course_bundle(self, osm_id: str, diag: dict = None) -> dict:
        m = OSM_ID_RE.match(osm_id)
        if not m:
            raise ValueError("Invalid OSM course ID (expected way/<id> or relation/<id>)")
        if diag is not None:
            diag["id"] = osm_id

        cached = self._read_disk_cache(osm_id)
        if cached is not None:
            if diag is not None:
                diag["cache"] = "hit"
                self._apply_bundle_diag(cached, diag)
            return cached

        with self._locks_guard:
            lock = self._build_locks[osm_id]

        with lock:
            cached = self._read_disk_cache(osm_id)
            if cached is not None:
                if diag is not None:
                    diag["cache"] = "hit"
                    self._apply_bundle_diag(cached, diag)
                return cached
            if diag is not None:
                diag["cache"] = "miss"
            course, feats = self._fetch_osm_course(m.group(1), m.group(2), diag=diag)
            t_b0 = time.monotonic()
            ttl_s = None
            try:
                feats, credit = drawn.add_missing(osm_id, feats)
                bundle = self.build_bundle(osm_id, course, feats, diag=diag)
                if credit:
                    bundle["course"]["src"] += "; " + credit
                full, ttl_s = self._replace_partial(osm_id, course, bundle, diag)
                bundle = full or bundle
            except LookupError:
                # Paid data first: its holes are numbered, which the AI extractor's aren't.
                bundle = self.paid.get_bundle(osm_id, course, diag=diag) if self.paid else None
                if bundle is None:
                    bundle = self._try_ai_fallback(osm_id, course, diag=diag)
                if bundle is None:
                    raise
            if diag is not None:
                diag["build_ms"] = int((time.monotonic() - t_b0) * 1000)
                self._apply_bundle_diag(bundle, diag)
            self._write_disk_cache(osm_id, bundle, ttl_s)
            return bundle

    def _replace_partial(self, osm_id: str, course: dict, bundle: dict, diag: dict = None) -> tuple:
        """(paid course or None, cache seconds or None) when OSM has only a few of a course's holes.

        The paid course is used whole: its holes are never mixed with OSM's, whose licence
        (ODbL) would then cover the mixture.
        """
        n = len(bundle["course"]["holes"])
        if not self.paid or not paid_courses.may_be_partial(course, n):
            return None, None
        note = diag if diag is not None else {}
        full = self.paid.get_bundle(osm_id, course, diag=note, min_greens=paid_courses.WORTH_IT * n)
        # If it couldn't be checked just now, try again in an hour instead of in a week.
        retry = full is None and note.get("paid") in ("store_down", "limit", "error")
        return full, 3600 if retry else None

    @staticmethod
    def _supports_ai_imagery(bounds: dict) -> bool:
        """True when free open-license high-res imagery covers the course bbox (US NAIP)."""
        s = bounds.get("minlat", 0.0)
        w = bounds.get("minlon", 0.0)
        in_conus = (24.0 <= s <= 50.0) and (-125.5 <= w <= -66.5)
        in_hi = (18.5 <= s <= 22.5) and (-161.0 <= w <= -154.0)
        return in_conus or in_hi

    def _try_ai_fallback(self, osm_id: str, course: dict, diag: dict = None):
        """Delegate unmapped courses inside open-imagery regions to the Modal GPU extractor."""
        if not self.ai_url:
            return None
        bounds = course.get("bounds") or {}
        if not self._supports_ai_imagery(bounds):
            return None
        pad = 0.0006
        payload = {
            "id": osm_id,
            "name": (course.get("tags", {}).get("name") or "Golf Course").strip(),
            "bbox": [
                bounds["minlat"] - pad,
                bounds["minlon"] - pad,
                bounds["maxlat"] + pad,
                bounds["maxlon"] + pad,
            ],
            "boundary": course.get("boundary"),
        }
        headers = {"User-Agent": USER_AGENT, "Content-Type": "application/json"}
        if self.ai_token:
            headers["Authorization"] = f"Bearer {self.ai_token}"
        try:
            r = requests.post(self.ai_url, json=payload, headers=headers, timeout=45)
            if r.status_code != 200:
                return None
            bundle = r.json()
            if isinstance(bundle, dict) and isinstance(bundle.get("course", {}).get("holes"), list) and bundle["course"]["holes"]:
                if diag is not None:
                    diag["fetch_src"] = "ai_modal"
                return bundle
        except (requests.RequestException, ValueError):
            pass
        return None

    @staticmethod
    def _apply_bundle_diag(bundle: dict, diag: dict):
        meta = bundle.get("_meta") or {}
        if meta.get("hole_src"):
            diag["hole_src"] = meta["hole_src"]
        if meta.get("tag_summary"):
            diag["tag_summary"] = meta["tag_summary"]
        diag["maps_count"] = len(bundle.get("maps") or {})
        course = bundle.get("course") or {}
        if course.get("name"):
            diag["course_name"] = course["name"]

    def _fetch_osm_course(self, osm_type: str, osm_num: str, diag: dict = None):
        course = None
        t0 = time.monotonic()
        # 1. Fast course bbox lookup via Nominatim (<1s, avoids slow Overpass relation bb scans).
        try:
            prefix = "R" if osm_type == "relation" else "W"
            r = requests.get(
                "https://nominatim.openstreetmap.org/lookup",
                params={"osm_ids": f"{prefix}{osm_num}", "format": "geojson", "polygon_geojson": "1"},
                headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
                timeout=8,
            )
            r.raise_for_status()
            feats_geo = r.json().get("features") or []
            if feats_geo and len(feats_geo[0].get("bbox") or []) >= 4:
                f0 = feats_geo[0]
                w0, s0, e0, n0 = f0["bbox"][:4]
                course = {
                    "type": osm_type,
                    "id": int(osm_num),
                    "tags": {"name": (f0.get("properties") or {}).get("name") or "Golf Course"},
                    "bounds": {"minlat": s0, "minlon": w0, "maxlat": n0, "maxlon": e0},
                    "boundary": f0.get("geometry"),
                }
                if diag is not None:
                    diag["lookup_src"] = "nominatim"
        except (requests.RequestException, ValueError):
            pass

        if course is None:
            # 1b. The OSM main API is run separately, so it often still answers when Nominatim doesn't.
            try:
                found = extract_course.osm_api_object(osm_type, osm_num)
                if found is not None:
                    rings = [[[lo, la] for la, lo in r] for r in extract_course.rings_ll(found)]
                    course = {k: found[k] for k in ("type", "id", "tags", "bounds")}
                    closed = [r for r in rings if len(r) >= 4 and r[0] == r[-1]]
                    if rings and len(closed) == len(rings):
                        course["boundary"] = {"type": "MultiPolygon", "coordinates": [[r] for r in rings]}
                    if diag is not None:
                        diag["lookup_src"] = "osm_api"
            except (requests.RequestException, ValueError, KeyError):
                pass

        if course is None:
            els = overpass_fast(f"[out:json][timeout:10];{osm_type}({osm_num});out tags bb;", timeout_s=10)
            if not els or "bounds" not in els[0]:
                raise LookupError("Golf course not found on OpenStreetMap")
            course = els[0]
            if diag is not None:
                diag["lookup_src"] = "overpass"

        t1 = time.monotonic()
        if diag is not None:
            diag["lookup_ms"] = int((t1 - t0) * 1000)
            diag["course_name"] = (course.get("tags", {}).get("name") or "").strip()[:48]

        s, w, n, e = extract_course.padded(course["bounds"])
        # 2. Fetch course golf features: try OSM main API first for normal-sized courses
        #    (fast and reliable from cloud IPs), with fast Overpass failover for huge bboxes.
        feats = None
        if (n - s) <= 0.04 and (e - w) <= 0.04:
            try:
                all_els = extract_course.osm_api((s, w, n, e))
                feats = [
                    x for x in all_els
                    if extract_course.is_feature(x)
                    and x["bounds"]["maxlat"] >= s and x["bounds"]["minlat"] <= n
                    and x["bounds"]["maxlon"] >= w and x["bounds"]["minlon"] <= e
                ]
                if diag is not None:
                    diag["fetch_src"] = "osm_api"
            except (requests.RequestException, ValueError):
                feats = None

        if feats is None:
            feats = overpass_fast(
                f"[out:json][timeout:15];"
                f'(way["golf"]({s},{w},{n},{e});'
                f'relation["golf"]({s},{w},{n},{e});'
                f'way["natural"="water"]({s},{w},{n},{e}););'
                f"out geom;",
                timeout_s=12,
            )
            if diag is not None:
                diag["fetch_src"] = "overpass"

        if diag is not None:
            diag["fetch_ms"] = int((time.monotonic() - t1) * 1000)
            diag["feats"] = len(feats)
        return course, feats

    @staticmethod
    def build_bundle(osm_id: str, course: dict, feats: list, diag: dict = None) -> dict:
        holes, _report, counts, unnumbered, _flipped, _shared = extract_course.build(course, feats)
        n_hole_ways = counts.get("hole", 0)
        n_greens = counts.get("green", 0)
        n_tees = counts.get("tee", 0)
        n_fairways = counts.get("fairway", 0)
        n_bunkers = counts.get("bunker", 0)
        n_water = counts.get("water_hazard", 0) + counts.get("lateral_water_hazard", 0) + counts.get("water(natural)", 0)
        tag_summary = f"h={n_hole_ways},g={n_greens},t={n_tees},f={n_fairways},b={n_bunkers},w={n_water}"
        if not holes:
            hole_src = "none"
        elif n_hole_ways > 0 and unnumbered < n_hole_ways:
            hole_src = "numbered"
        elif n_hole_ways > 0:
            hole_src = "unnumbered"
        else:
            hole_src = "synthesized"
        if diag is not None:
            diag["feats"] = len(feats)
            diag["tag_summary"] = tag_summary
            diag["hole_src"] = hole_src
            diag["course_name"] = (course.get("tags", {}).get("name") or "Golf Course").strip()[:48]
        if not holes:
            raise LookupError("No mapped golf holes found for this course on OpenStreetMap")

        # Deduplicate duplicate hole numbers (prefer holes with matched greens + maps).
        by_num = {}
        for h in holes:
            n = h["n"]
            existing = by_num.get(n)
            if existing is None or ("map" in h and "map" not in existing):
                by_num[n] = h
        ordered = [by_num[k] for k in sorted(by_num)]

        maps = {}
        compact_holes = []
        for h in ordered:
            h_copy = dict(h)
            m = h_copy.pop("map", None)
            h_copy.pop("fairway_inferred", None)
            if h_copy.get("par") is None:
                length = h_copy.get("len", 350)
                h_copy["par"] = 3 if length < 225 else (5 if length > 430 else 4)
            if h_copy.get("hcp") is None:
                h_copy.pop("hcp", None)
            if m is not None:
                maps[str(h_copy["n"])] = m
            compact_holes.append(h_copy)

        name = (course.get("tags", {}).get("name") or "Golf Course").strip()
        return {
            "course": {
                "id": osm_id,
                "name": name,
                "src": "OpenStreetMap contributors (ODbL)",
                "hasMaps": len(maps) > 0,
                "holes": compact_holes,
            },
            "maps": maps,
            "_meta": {
                "hole_src": hole_src,
                "tag_summary": tag_summary,
            },
        }


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


def dispatch(
    service: CourseService,
    limiter: RateLimiter,
    path: str,
    query: dict,
    client_ip: str,
    diag: dict = None,
    stats: StatsCollector = None,
    auth_header: str = "",
):
    """Route one HTTP request; returns (status_code, payload_dict, cache_seconds)."""
    if path == "/" or path == "/health":
        return 200, {
            "ok": True,
            "service": "opengolf-api",
            "version": SERVICE_VERSION,
            "endpoints": ["/health", "/v1/nearby", "/v1/search", "/v1/course", "/v1/hole", "/v1/ping", "/v1/stats"],
            "attribution": "Data (c) OpenStreetMap contributors (ODbL)",
        }, 0

    def param(name: str, default: str = "") -> str:
        vals = query.get(name)
        return vals[0] if vals else default

    if path == "/v1/stats":
        if STATS_TOKEN:
            supplied = param("token")
            if not supplied and auth_header.lower().startswith("bearer "):
                supplied = auth_header[7:].strip()
            if supplied != STATS_TOKEN:
                return 403, {"error": "Forbidden"}, 0
        collector = stats or _default_stats
        return 200, collector.snapshot(), 0

    if not limiter.allow(client_ip):
        return 429, {"error": "Rate limit exceeded"}, 0

    try:
        if path == "/v1/ping":
            ping = parse_ping(param("app"), param("id"), param("v"), param("m"))
            if diag is not None:
                diag["ping"] = ping
            return 200, {"ok": True}, 0

        if path == "/v1/nearby":
            lat = float(param("lat"))
            lon = float(param("lon"))
            if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
                return 400, {"error": "Invalid lat/lon range"}, 0
            radius = int(param("radius", "50000"))
            return 200, service.find_nearby(lat, lon, radius, diag=diag), 300

        if path == "/v1/search":
            q = param("q").strip()
            if len(q) < 2:
                return 400, {"error": "Query 'q' must be at least 2 characters"}, 0
            return 200, service.search_courses(q, diag=diag), 600

        if path == "/v1/course":
            osm_id = param("id").strip()
            bundle = service.get_course_bundle(osm_id, diag=diag)
            bought = (bundle.get("_meta") or {}).get("hole_src") in paid_courses.VENDORS
            if bought and not service.paid_limit.allow(client_ip, osm_id):
                return 429, {"error": "Daily limit for this course data reached"}, 0
            return 200, bundle["course"], 0 if bought else 3600

        if path == "/v1/hole":
            osm_id = param("id").strip()
            n_str = param("n").strip()
            if not n_str.isdigit():
                return 400, {"error": "Invalid hole number 'n'"}, 0
            bundle = service.get_course_bundle(osm_id, diag=diag)
            hole_map = bundle["maps"].get(n_str)
            if hole_map is None:
                return 404, {"error": f"No map available for hole {n_str}"}, 0
            return 200, hole_map, 86400

        return 404, {"error": "Not found"}, 0
    except ValueError as ex:
        return 400, {"error": str(ex)}, 0
    except LookupError as ex:
        return 404, {"error": str(ex)}, 0
    except Exception as ex:
        if diag is not None:
            diag["err_detail"] = f"{ex.__class__.__name__}: {str(ex)[:90]}"
        return 502, {"error": f"Upstream data error: {ex.__class__.__name__}"}, 0


_default_service = CourseService(
    paid=paid_courses.from_env(os.environ, AI_EXTRACTOR_URL, AI_EXTRACTOR_TOKEN, USER_AGENT),
)
_default_limiter = RateLimiter(RATE_LIMIT_PER_MIN)
_default_stats = StatsCollector(sync_url=STATS_SYNC_URL, sync_token=STATS_SYNC_TOKEN)
if STATS_SYNC_URL:
    atexit.register(_default_stats.flush, 5.0)


def format_request_log(
    path: str,
    query: dict,
    status: int,
    payload: dict,
    elapsed_ms: int,
    diag: dict = None,
    client_family: str = "",
) -> str:
    """Build a single-line, privacy-safe operational log (no IPs or GPS coordinates)."""
    diag = diag or {}

    def qval(name: str) -> str:
        vals = query.get(name)
        return (vals[0] if vals else "").replace("\n", " ").replace("\r", " ").strip()

    parts = [f"[opengolf-api] GET {path}", f"status={status}", f"ms={elapsed_ms}"]
    if diag.get("cache"):
        parts.append(f"cache={diag['cache']}")
    if client_family:
        parts.append(f"ua={client_family}")

    if path == "/v1/nearby":
        if diag.get("src"):
            parts.append(f"src={diag['src']}")
        if status == 200 and isinstance(payload.get("courses"), list):
            parts.append(f"results={len(payload['courses'])}")
            top = diag.get("top") or (payload["courses"][0].get("name") if payload["courses"] else "")
            if top:
                parts.append(f"top={str(top)[:40]!r}")
    elif path == "/v1/search":
        q = qval("q")[:48]
        if q:
            parts.append(f"q={q!r}")
        if diag.get("matched_q"):
            parts.append(f"matched={str(diag['matched_q'])[:48]!r}")
        if status == 200 and isinstance(payload.get("courses"), list):
            parts.append(f"results={len(payload['courses'])}")
            if "golf_hits" in diag:
                parts.append(f"golf={diag['golf_hits']}")
    elif path == "/v1/course":
        osm_id = qval("id")[:32]
        if osm_id:
            parts.append(f"id={osm_id}")
        name = str((payload.get("name") if status == 200 else None) or diag.get("course_name") or "")[:48]
        if name:
            parts.append(f"name={name!r}")
        if status == 200:
            holes = payload.get("holes")
            nh = len(holes) if isinstance(holes, list) else 0
            nm = diag.get("maps_count")
            parts.append(f"holes={nh}")
            parts.append(f"maps={nm}/{nh}" if nm is not None else f"maps={bool(payload.get('hasMaps'))}")
        if diag.get("hole_src"):
            parts.append(f"hole_src={diag['hole_src']}")
        if diag.get("paid"):
            parts.append(f"paid={diag['paid']}")
        if diag.get("cache") == "miss":
            timing = []
            if "lookup_ms" in diag:
                timing.append(f"lookup={diag['lookup_ms']}ms")
            if "fetch_ms" in diag:
                src = f"/{diag['fetch_src']}" if diag.get("fetch_src") else ""
                timing.append(f"fetch={diag['fetch_ms']}ms{src}")
            if "build_ms" in diag:
                timing.append(f"build={diag['build_ms']}ms")
            if timing:
                parts.append("timing=" + "+".join(timing))
        if diag.get("tag_summary"):
            parts.append(f"tags({diag['tag_summary']})")
    elif path == "/v1/ping" and diag.get("ping"):
        # Never log the ID.
        parts.append(f"app={diag['ping']['app']}")
        parts.append(f"v={diag['ping']['v']}")
    elif path == "/v1/hole":
        osm_id = qval("id")[:32]
        n = qval("n")[:8]
        if osm_id:
            parts.append(f"id={osm_id}")
        if n:
            parts.append(f"n={n}")

    if status >= 400:
        err = diag.get("err_detail") or (payload.get("error") if isinstance(payload, dict) else "")
        if err:
            parts.append(f"err={str(err)[:100]!r}")
    return " ".join(parts)


def wsgi_app(environ, start_response):
    t0 = time.monotonic()
    path = environ.get("PATH_INFO", "/")
    query = parse_qs(environ.get("QUERY_STRING", ""))
    client_ip = (environ.get("HTTP_X_FORWARDED_FOR") or environ.get("REMOTE_ADDR") or "unknown").split(",")[0].strip()
    client_family = classify_client(environ.get("HTTP_USER_AGENT", ""))
    auth_header = environ.get("HTTP_AUTHORIZATION", "")
    diag = {}
    status, payload, max_age = dispatch(
        _default_service, _default_limiter, path, query, client_ip,
        diag=diag, stats=_default_stats, auth_header=auth_header,
    )
    body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
    elapsed_ms = int((time.monotonic() - t0) * 1000)
    _default_stats.record(path, status, elapsed_ms, client_family, diag, payload)
    if path not in ("/", "/health", "/v1/stats") or status >= 400:
        print(format_request_log(path, query, status, payload, elapsed_ms, diag=diag, client_family=client_family), flush=True)
    status_text = {200: "200 OK", 400: "400 Bad Request", 403: "403 Forbidden",
                   404: "404 Not Found", 429: "429 Too Many Requests",
                   502: "502 Bad Gateway"}.get(status, f"{status} Error")
    headers = [
        ("Content-Type", "application/json; charset=utf-8"),
        ("Content-Length", str(len(body))),
        ("Cache-Control", f"public, max-age={max_age}" if max_age > 0 else "no-store"),
    ]
    start_response(status_text, headers)
    return [body]


def make_handler(service: CourseService, limiter: RateLimiter):
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)
            client_ip = self.headers.get("X-Forwarded-For", self.client_address[0]).split(",")[0].strip()
            status, payload, max_age = dispatch(service, limiter, parsed.path, query, client_ip)
            body = json.dumps(payload, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", f"public, max-age={max_age}" if max_age > 0 else "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):
            sys.stderr.write(f"[opengolf-api] {self.address_string()} {fmt % args}\n")

    return Handler


def main():
    ap = argparse.ArgumentParser(description="OpenGolf Course API Server")
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8080")))
    ap.add_argument("--cache-dir", default=CACHE_DIR)
    args = ap.parse_args()

    service = CourseService(cache_dir=args.cache_dir)
    limiter = RateLimiter(RATE_LIMIT_PER_MIN)
    httpd = ThreadingHTTPServer((args.host, args.port), make_handler(service, limiter))
    print(f"OpenGolf API v{SERVICE_VERSION} listening on http://{args.host}:{args.port} (cache: {args.cache_dir})")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
