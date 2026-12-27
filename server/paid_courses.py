"""
Paid fallback for courses OpenStreetMap has no holes for, or only a few of them.

golfdata.io is the default: green middles and scorecards, 1 request each, searching is free.
golfapi.io is kept but off unless OPENGOLF_PAID_PROVIDER=golfapi: it adds fronts, backs and tees.

Each course is bought once and kept for good in a store. If the store can't be reached, nothing
is bought. Buy golfdata.io's one-off requests, not a plan: courses bought on a plan have to be
deleted when it ends.

Never commit their data or the API keys: this repository is public.
"""
import hashlib
import json
import math
import os
import re
import tempfile
import threading
import time
import unicodedata

import requests

NAMED_KM = 5.0          # a club with a matching name can be this far from the course's middle
UNNAMED_KM = 1.0        # without a matching name it has to be practically on top of it
GREENS_SHARE = 0.75     # skip a course unless this share of its holes have a green
INSIDE_SHARE = 0.7      # this share of greens must fall inside the OpenStreetMap outline
FEW_HOLES = 9           # OpenStreetMap having fewer holes than this may mean a half-mapped course
WORTH_IT = 2            # then the paid course replaces it if it has this many times the greens
MIN_AREA_M2 = 150_000   # smaller outlines are short courses, or single holes drawn as a course
MISS_TTL_S = 7 * 86400  # ask again after a week about a course they didn't have
YARD_M = 0.9144

_GENERIC = {"golf", "club", "course", "country", "the", "and", "of", "at", "de", "links", "resort",
            "estate", "gc", "cc", "g", "c", "san"}


class StoreError(Exception):
    """The permanent store can't be read or written."""


class DirStore:
    """Keeps bought courses in a folder (local use)."""

    def __init__(self, folder: str):
        self.folder = folder

    def _path(self, osm_id: str) -> str:
        return os.path.join(self.folder, hashlib.sha256(osm_id.encode("utf-8")).hexdigest()[:24] + ".json")

    def get(self, osm_id: str):
        try:
            with open(self._path(osm_id), "r", encoding="utf-8") as fh:
                return json.load(fh)
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as ex:
            raise StoreError(str(ex)) from ex

    def put(self, osm_id: str, record: dict):
        try:
            os.makedirs(self.folder, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.folder, prefix=".tmp_")
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(record, fh, separators=(",", ":"))
            os.replace(tmp, self._path(osm_id))
        except OSError as ex:
            raise StoreError(str(ex)) from ex


class RemoteStore:
    """Keeps bought courses on the Modal Volume (PaidCourses in ai_extractor/modal_app.py)."""

    def __init__(self, url: str, token: str = ""):
        self.url = url
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}

    def _post(self, body: dict) -> dict:
        try:
            r = requests.post(self.url, json=body, headers=self.headers, timeout=15)
            data = r.json() if r.status_code == 200 else None
        except (requests.RequestException, ValueError) as ex:
            raise StoreError(ex.__class__.__name__) from ex
        if not isinstance(data, dict) or data.get("ok") is not True:
            raise StoreError(f"HTTP {r.status_code}")
        return data

    def get(self, osm_id: str):
        return self._post({"op": "get", "id": osm_id}).get("record")

    def put(self, osm_id: str, record: dict):
        self._post({"op": "put", "id": osm_id, "record": record})


def name_words(name: str) -> list:
    text = unicodedata.normalize("NFKD", (name or "").lower().replace("đ", "d"))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return [w for w in re.findall(r"[a-z0-9]+", text) if w not in _GENERIC]


def _num(value, default=0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def pick_course(name: str, listings: list):
    """Choose the listing that is this course, preferring the most complete version. None if unsure."""
    words = name_words(name)
    best, best_key = None, None
    for c in listings:
        if c["holes"] < 1 or c["greens"] < GREENS_SHARE * c["holes"]:
            continue
        theirs = name_words(c["club"]) + name_words(c["course"])
        match = len(set(words) & set(theirs)) / len(set(words)) if words else 0.0
        if words and "".join(words) in "".join(theirs):  # "Magalies Park" and "Magaliespark"
            match = 1.0
        named = match >= 0.5
        if c["km"] > (NAMED_KM if named else UNNAMED_KM):
            continue
        # "A + A" is one nine played twice; the same club usually lists "A + B" too.
        nines = [p.strip().lower() for p in re.split(r"[+/]", c["course"])]
        key = (
            named, round(match, 2), -round(c["km"], 1), len(nines) < 2 or nines[0] != nines[1],
            c["holes"] == 18, c["has_tees"], c["greens"], c["updated"],
        )
        if best_key is None or key > best_key:
            best, best_key = c, key
    return best


def _inside_ring(lon: float, lat: float, ring: list) -> bool:
    hit = False
    for (x1, y1), (x2, y2) in zip(ring, ring[1:] + ring[:1]):
        if (y1 > lat) != (y2 > lat) and lon < (x2 - x1) * (lat - y1) / (y2 - y1) + x1:
            hit = not hit
    return hit


def inside_course(lat: float, lon: float, course: dict) -> bool:
    geom = course.get("boundary") or {}
    polys = {"Polygon": [geom.get("coordinates")], "MultiPolygon": geom.get("coordinates")}.get(geom.get("type"))
    if polys:
        return any(_inside_ring(lon, lat, [p[:2] for p in poly[0]]) for poly in polys)
    b = course["bounds"]
    return b["minlat"] <= lat <= b["maxlat"] and b["minlon"] <= lon <= b["maxlon"]


def may_be_partial(course: dict, osm_holes: int) -> bool:
    """True when OpenStreetMap seems to have only some of a full-size course's holes."""
    b = course.get("bounds")
    if not b or osm_holes >= FEW_HOLES:
        return False
    k = math.cos(math.radians(b["minlat"]))
    return (b["maxlat"] - b["minlat"]) * (b["maxlon"] - b["minlon"]) * k * 111_200 ** 2 >= MIN_AREA_M2


def known_greens(bundle: dict) -> int:
    return sum("m" in h for h in bundle["course"]["holes"])


def _metres(a: list, b: list) -> float:
    k = math.cos(math.radians(a[0] / 1e6))
    return 0.1112 * math.hypot(a[0] - b[0], (a[1] - b[1]) * k)


def fits(points: dict, course: dict) -> bool:
    mids = [w["m"] for w in points.values() if "m" in w]
    inside = sum(inside_course(m[0] / 1e6, m[1] / 1e6, course) for m in mids)
    return bool(mids) and inside >= INSIDE_SHARE * len(mids)


def build_bundle(osm_id: str, course: dict, points: dict, card: dict, vendor) -> dict:
    """The watch's course format. Holes whose green isn't known keep their par and length."""
    def listed(key: str, n: int, low: int, high: int):
        vals = card.get(key) or []
        v = int(_num(vals[n - 1])) if len(vals) >= n else 0
        return v if low <= v <= high else None

    holes = []
    for n in range(1, min(18, card["holes"]) + 1):
        where = points.get(str(n), {})
        length = listed("len", n, 1, 999)
        if length is None:
            length = round(_metres(where["tee"], where["m"])) if "tee" in where and "m" in where else 0
        par = listed("par", n, 3, 6)
        if par is None:
            guess = length or 350
            par = 3 if guess < 225 else (5 if guess > 430 else 4)
        hole = {"n": n, "par": par, "len": length, **where}
        hcp = listed("hcp", n, 1, 18)
        if hcp is not None:
            hole["hcp"] = hcp
        holes.append(hole)

    # With no tees, the watch starts a round on the nearest green's hole, which on the first tee is
    # usually the 9th or 18th. So say hole 1 starts somewhere between those two greens. (Real tees
    # put 7 of 8 test courses on hole 1 this way, against 0 of 8 without it.)
    if holes and not any("tee" in h for h in holes):
        ends = [holes[i]["m"] for i in (len(holes) - 1, 8) if i < len(holes) and "m" in holes[i]]
        if ends:
            holes[0]["tee"] = ends[0]
            if ends[-1] != ends[0]:
                holes[0]["tee2"] = ends[-1]
    return {
        "course": {
            "id": osm_id,
            "name": (course.get("tags", {}).get("name") or "Golf Course").strip(),
            "src": vendor.src,
            "hasMaps": False,
            "holes": holes,
        },
        "maps": {},
        "_meta": {"hole_src": vendor.name},
    }


class _Vendor:
    """Shared request handling. `left` is how many requests the account has, when known."""
    name = src = url = ""
    free_search = False
    reserve = 0.0  # stop buying below this many requests

    def __init__(self, key: str, user_agent: str):
        self._key = key
        self._agent = user_agent
        self.left = None

    def _call(self, path: str, params: dict = None):
        """One request. Returns None on any failure, without ever exposing the key."""
        status, data = "error", None
        try:
            # No redirects: they could carry the key to another site.
            r = requests.get(
                self.url + path, params=params, timeout=12, allow_redirects=False,
                headers={"Authorization": f"Bearer {self._key}", "User-Agent": self._agent, "Accept": "application/json"},
            )
            status = r.status_code
            data = r.json() if status == 200 else None
            self._note_left(r, data)
        except (requests.RequestException, ValueError):
            data = None
        if not isinstance(data, dict):
            print(f"[{self.name}] /{path.split('/')[1]} failed: {status}", flush=True)
            return None
        return data

    def _note_left(self, response, data):
        raise NotImplementedError


class GolfData(_Vendor):
    name, src, url = "golfdata", "golfdata.io", "https://api.golfdata.io/v1"
    free_search = True
    reserve = 2.0

    def _note_left(self, response, data):
        left = response.headers.get("X-Quota-Remaining")
        if left is not None:
            self.left = _num(left, None)

    def search(self, lat: float, lon: float):
        data = self._call("/clubs", {
            "lat": lat, "lng": lon, "radius_km": NAMED_KM, "limit": 50, "include_unrated": "true",
        })
        if data is None:
            return None
        return [{
            "id": c["id"], "club": club.get("name") or "", "course": c.get("course_name") or "",
            "km": _num(item.get("distance_km"), 1e9), "holes": int(_num(c.get("holes_count"))),
            "greens": int(_num(c.get("greens_count"))), "has_tees": False, "updated": 0.0,
        } for item in data.get("data") or [] for club in [item.get("club") or {}] for c in club.get("courses") or []]

    def points(self, cid: str):
        data = self._call(f"/courses/{cid}/greens", {"include_unrated": "true"})
        if data is None:
            return None
        return {
            str(g["hole"]): {"m": [round(g["lat"] * 1e6), round(g["lon"] * 1e6)]}
            for g in data.get("greens") or [] if g.get("lat") is not None and g.get("lon") is not None
        }

    def card(self, cid: str):
        data = self._call(f"/courses/{cid}", {"include_unrated": "true"})
        if data is None:
            return None
        tees = [[_num(v) for v in t.get("distances_m") or []] for t in data.get("tees") or []]
        return {
            "holes": int(_num(data.get("holes_count"), 18)), "par": data.get("par_men"),
            "hcp": data.get("index_men"), "len": max(tees, key=sum, default=[]),
        }


class GolfApi(_Vendor):
    name, src, url = "golfapi", "GolfAPI.io", "https://golfapi.io/api/v2.3"
    reserve = 3.0
    GREEN, FRONT_TEE, BACK_TEE = 1, 11, 12

    def _note_left(self, response, data):
        if isinstance(data, dict) and data.get("apiRequestsLeft") is not None:
            self.left = _num(data["apiRequestsLeft"], None)

    def search(self, lat: float, lon: float):
        data = self._call("/courses", {"lat": lat, "lng": lon, "measureUnit": "km"})
        if data is None:
            return None
        out = []
        for c in data.get("courses") or []:
            holes, points = int(_num(c.get("numHoles"))), int(_num(c.get("numCoordinates")))
            out.append({
                "id": str(c.get("courseID")), "club": c.get("clubName") or "", "course": c.get("courseName") or "",
                "km": _num(c.get("distance"), 1e9), "holes": holes,
                "greens": min(holes, points // 3) if int(_num(c.get("hasGPS"))) == 1 else 0,
                "has_tees": points >= 5 * holes, "updated": _num(c.get("timestampUpdated")),
            })
        return out

    def points(self, cid: str):
        data = self._call(f"/coordinates/{cid}")
        if data is None:
            return None
        out = {}
        for p in data.get("coordinates") or []:
            kind = int(_num(p.get("poi")))
            key = {self.GREEN: {1: "f", 2: "m", 3: "b"}.get(int(_num(p.get("location")))),
                   self.BACK_TEE: "tee", self.FRONT_TEE: "tee2"}.get(kind)
            lat, lon = _num(p.get("latitude"), None), _num(p.get("longitude"), None)
            if key and lat is not None and lon is not None:
                out.setdefault(str(int(_num(p.get("hole")))), {}).setdefault(key, [round(lat * 1e6), round(lon * 1e6)])
        for w in out.values():
            if "m" not in w and "f" in w and "b" in w:
                w["m"] = [round((w["f"][i] + w["b"][i]) / 2) for i in (0, 1)]
            if "tee" not in w and "tee2" in w:
                w["tee"] = w["tee2"]
            if w.get("tee2") == w.get("tee"):
                w.pop("tee2", None)
        return out

    def card(self, cid: str):
        data = self._call(f"/courses/{cid}")
        if data is None:
            return None
        unit = YARD_M if data.get("measure") == "y" else 1.0
        tees = [[round(_num(t.get(f"length{n}")) * unit) for n in range(1, 19)] for t in data.get("tees") or []]
        return {
            "holes": int(_num(data.get("numHoles"), 18)), "par": data.get("parsMen"),
            "hcp": data.get("indexesMen"), "len": max(tees, key=sum, default=[]),
        }


class PaidCourses:
    """Looks a course up in the store, and buys it if it isn't there."""

    def __init__(self, vendor: _Vendor, store, max_new_per_day: int = 10):
        self.vendor = vendor
        self._store = store
        self._max_new = max_new_per_day
        self._lock = threading.Lock()
        self._day = None
        self._new_today = 0

    def _may_buy(self) -> bool:
        with self._lock:
            today = int(time.time() // 86400)
            if today != self._day:
                self._day, self._new_today = today, 0
            low = self.vendor.left is not None and self.vendor.left < self.vendor.reserve
            if self._new_today >= self._max_new or low:
                print(f"[{self.vendor.name}] not buying: daily limit or low balance, left={self.vendor.left}", flush=True)
                return False
            self._new_today += 1
            return True

    def _save(self, osm_id: str, **record):
        record.update(vendor=self.vendor.name, ts=int(time.time()))
        for attempt in (1, 2):
            try:
                self._store.put(osm_id, record)
                return
            except StoreError as ex:
                print(f"[{self.vendor.name}] save failed (try {attempt}): {ex}", flush=True)

    def get_bundle(self, osm_id: str, course: dict, diag: dict = None, min_greens: int = 0):
        """The course's bundle, or None if they don't have it (or we can't buy it right now).

        A course with fewer than `min_greens` greens isn't bought or returned.
        """
        note = diag if diag is not None else {}
        try:
            saved = self._store.get(osm_id) or {}
        except StoreError as ex:
            note["paid"] = "store_down"
            print(f"[{self.vendor.name}] store unreachable, not buying: {ex}", flush=True)
            return None
        if saved.get("vendor") != self.vendor.name:
            saved = {}
        if saved.get("bundle"):
            if known_greens(saved["bundle"]) < min_greens:
                note["paid"] = "too_few"
                return None
            note["paid"] = "saved"
            return saved["bundle"]

        points, cid = saved.get("points"), saved.get("vendor_id")
        if not points:
            if saved and time.time() - saved["ts"] < MISS_TTL_S:
                note["paid"] = "known_miss"
                return None
            if not self.vendor.free_search and not self._may_buy():
                note["paid"] = "limit"
                return None
            b = course["bounds"]
            listings = self.vendor.search(
                round((b["minlat"] + b["maxlat"]) / 2, 5), round((b["minlon"] + b["maxlon"]) / 2, 5))
            if listings is None:
                note["paid"] = "error"
                return None
            pick = pick_course(course.get("tags", {}).get("name") or "", listings)
            if pick is None:
                note["paid"] = "miss"
                self._save(osm_id)
                return None
            if pick["greens"] < min_greens:
                note["paid"] = "too_few"
                self._save(osm_id)
                return None
            cid = pick["id"]
            if self.vendor.free_search and not self._may_buy():
                note["paid"] = "limit"
                return None
            points = self.vendor.points(cid)
            if points is None:
                note["paid"] = "error"
                return None
            if not fits(points, course):
                note["paid"] = "wrong_place"
                self._save(osm_id, vendor_id=cid)
                return None
        card = self.vendor.card(cid)
        if card is None:
            note["paid"] = "error"
            self._save(osm_id, vendor_id=cid, points=points)  # paid for: next time only the card is needed
            return None
        bundle = build_bundle(osm_id, course, points, card, self.vendor)
        self._save(osm_id, vendor_id=cid, bundle=bundle)
        note["paid"] = "bought"
        print(f"[{self.vendor.name}] bought {osm_id}, requests left: {self.vendor.left}", flush=True)
        return bundle


class PersonLimit:
    """At most `most` different paid courses a day per address, so the data can't be copied in bulk."""

    def __init__(self, most: int = 20):
        self._most = most
        self._lock = threading.Lock()
        self._day = None
        self._seen = {}

    def allow(self, who: str, osm_id: str) -> bool:
        with self._lock:
            today = int(time.time() // 86400)
            if today != self._day:
                self._day, self._seen = today, {}
            seen = self._seen.setdefault(who, set())
            if osm_id not in seen and len(seen) >= self._most:
                return False
            seen.add(osm_id)
            return True


VENDORS = {v.name: v for v in (GolfData, GolfApi)}


def from_env(env, ai_url: str, ai_token: str, user_agent: str):
    """PaidCourses set up from environment variables, or None. Needs both a key and a permanent store."""
    name = env.get("OPENGOLF_PAID_PROVIDER", "").strip().lower() or "golfdata"
    if name not in VENDORS:
        return None
    key = env.get(f"OPENGOLF_{name.upper()}_KEY", "").strip()
    url = env.get("OPENGOLF_PAID_STORE_URL", "").strip()
    folder = env.get("OPENGOLF_PAID_STORE_DIR", "").strip()
    if not url and "golfextractorservice-extract" in ai_url:
        url = ai_url.replace("golfextractorservice-extract", "paidcourses-sync")
    if not key or not (url or folder):
        return None
    store = DirStore(folder) if folder else RemoteStore(url, ai_token)
    return PaidCourses(VENDORS[name](key, user_agent), store, int(env.get("OPENGOLF_PAID_DAILY_COURSES", "10")))
