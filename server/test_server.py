#!/usr/bin/env python3
"""Unit and HTTP integration tests for the OpenGolf Course API server."""
import json
import os
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

import requests

from server import drawn
from server.app import (
    CourseService,
    RateLimiter,
    StatsCollector,
    classify_client,
    dispatch,
    format_request_log,
    make_handler,
)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BURNS_RAW = os.path.join(ROOT, "burns_raw.json")


class CourseServerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.service = CourseService(cache_dir=self.tmp.name)
        self.limiter = RateLimiter(100)

    def tearDown(self):
        self.tmp.cleanup()

    def test_health(self):
        status, payload, _ = dispatch(self.service, self.limiter, "/health", {}, "127.0.0.1")
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])

    def test_invalid_osm_id_rejected(self):
        # Prevents Overpass QL injection attempts.
        for bad in ("node/123", "way/123;out;", "../etc/passwd", ""):
            status, payload, _ = dispatch(self.service, self.limiter, "/v1/course", {"id": [bad]}, "127.0.0.1")
            self.assertEqual(status, 400, f"expected 400 for {bad!r}")
            self.assertIn("error", payload)

    def test_invalid_lat_lon_rejected(self):
        status, _, _ = dispatch(self.service, self.limiter, "/v1/nearby", {"lat": ["999"], "lon": ["0"]}, "127.0.0.1")
        self.assertEqual(status, 400)

    def test_rate_limiting(self):
        tight = RateLimiter(2)
        self.assertEqual(dispatch(self.service, tight, "/v1/search", {"q": ["a"]}, "1.2.3.4")[0], 400)
        self.assertEqual(dispatch(self.service, tight, "/v1/search", {"q": ["a"]}, "1.2.3.4")[0], 400)
        self.assertEqual(dispatch(self.service, tight, "/v1/search", {"q": ["a"]}, "1.2.3.4")[0], 429)

    def test_format_request_log_privacy_and_fields(self):
        nearby_line = format_request_log(
            "/v1/nearby",
            {"lat": ["-35.22123"], "lon": ["149.00123"]},
            200,
            {"courses": [{"id": "way/1", "name": "Belconnen Golf Course"}, {"id": "way/2"}]},
            125,
            diag={"cache": "miss", "src": "nominatim", "top": "Belconnen Golf Course"},
            client_family="garmin_ios",
        )
        self.assertIn("GET /v1/nearby status=200 ms=125 cache=miss ua=garmin_ios src=nominatim results=2", nearby_line)
        self.assertIn("top='Belconnen Golf Course'", nearby_line)
        self.assertNotIn("-35.22", nearby_line)
        self.assertNotIn("149.00", nearby_line)

        course_line = format_request_log(
            "/v1/course",
            {"id": ["relation/4180856"]},
            200,
            {"name": "Belconnen Golf Course", "holes": [{}] * 18, "hasMaps": True},
            410,
            diag={
                "cache": "miss",
                "hole_src": "numbered",
                "maps_count": 18,
                "lookup_ms": 110,
                "fetch_ms": 220,
                "fetch_src": "osm_api",
                "build_ms": 80,
                "tag_summary": "h=18,g=18,t=30,f=14,b=20,w=2",
            },
        )
        self.assertIn("id=relation/4180856", course_line)
        self.assertIn("name='Belconnen Golf Course'", course_line)
        self.assertIn("holes=18 maps=18/18 hole_src=numbered", course_line)
        self.assertIn("timing=lookup=110ms+fetch=220ms/osm_api+build=80ms", course_line)
        self.assertIn("tags(h=18,g=18,t=30,f=14,b=20,w=2)", course_line)

        err_line = format_request_log("/v1/course", {"id": ["way/999"]}, 404, {"error": "Not found"}, 88)
        self.assertIn("status=404", err_line)
        self.assertIn("err='Not found'", err_line)

    def test_stats_collector_and_endpoint(self):
        stats = StatsCollector()
        stats.record(
            "/v1/course", 200, 320, classify_client("GarminConnect/4.77 CFNetwork/1496 Darwin/23.5"),
            {"cache": "miss", "hole_src": "synthesized", "maps_count": 18, "id": "relation/2624314"},
            {"id": "relation/2624314", "name": "Timber Creek Golf Club", "holes": [{}] * 18},
        )
        stats.record(
            "/v1/course", 404, 150, classify_client("okhttp/4.12.0"),
            {"cache": "miss", "hole_src": "none", "id": "way/295902655", "course_name": "Timber Creek Golf",
             "feats": 4, "tag_summary": "h=0,g=0,t=2,f=1,b=0,w=1"},
            {"error": "No mapped golf holes found for this course on OpenStreetMap"},
        )
        stats.record("/v1/search", 200, 110, "garmin_ios", {"cache": "miss"}, {"courses": []})

        status, snap, _ = dispatch(self.service, self.limiter, "/v1/stats", {}, "127.0.0.1", stats=stats)
        self.assertEqual(status, 200)
        self.assertEqual(snap["endpoints"]["/v1/course"]["count"], 2)
        self.assertEqual(snap["endpoints"]["/v1/course"]["errors"], 1)
        self.assertEqual(snap["hole_sources"]["synthesized"], 1)
        self.assertEqual(snap["hole_sources"]["none"], 1)
        self.assertEqual(snap["clients"]["garmin_ios"], 2)
        self.assertEqual(snap["clients"]["android"], 1)
        self.assertEqual(snap["zero_result_searches"], 1)
        self.assertEqual(snap["top_courses"][0]["id"], "relation/2624314")
        self.assertEqual(snap["recent_issues"][0]["tags"], "h=0,g=0,t=2,f=1,b=0,w=1")

    def test_dedupe_overlapping_osm_courses_prefers_full_relation(self):
        items = [
            {
                "id": "way/295902655",
                "name": "Timber Creek Golf",
                "dist": 450,
                "bbox": [30.665, -87.865, 30.668, -87.861],
            },
            {
                "id": "relation/2624314",
                "name": "Timber Creek Golf Club",
                "dist": 600,
                "bbox": [30.662, -87.872, 30.677, -87.855],
            },
            {
                "id": "relation/3998673",
                "name": "Quail Creek Golf Course",
                "dist": 9000,
                "bbox": [30.520, -87.890, 30.530, -87.875],
            },
        ]
        deduped = CourseService._dedupe_courses(items)
        self.assertEqual(len(deduped), 2)
        self.assertEqual(deduped[0]["id"], "relation/2624314")
        self.assertEqual(deduped[0]["dist"], 450)
        self.assertEqual(deduped[1]["id"], "relation/3998673")

    def test_ai_fallback_called_for_unmapped_us_course_and_skipped_outside_us(self):
        svc = CourseService(cache_dir=self.tmp.name, ai_url="https://modal.example/extract", ai_token="secret")
        us_course = {
            "type": "way", "id": 300710013,
            "tags": {"name": "Holly Hills Country Club"},
            "bounds": {"minlat": 30.784, "minlon": -87.784, "maxlat": 30.790, "maxlon": -87.772},
        }
        zim_course = {
            "type": "relation", "id": 7653064,
            "tags": {"name": "Borrowdale Brooke Golf Club"},
            "bounds": {"minlat": -17.723, "minlon": 31.134, "maxlat": -17.709, "maxlon": 31.151},
        }
        fake_ai_bundle = {
            "course": {
                "id": "way/300710013", "name": "Holly Hills Country Club",
                "src": "OpenGolf AI (naip 2025-09-17)", "hasMaps": True,
                "holes": [{"n": 1, "par": 4, "len": 350, "tee": [30785000, -87780000], "m": [30788000, -87778000]}],
            },
            "maps": {"1": {"views": []}},
            "_meta": {"hole_src": "ai_naip"},
        }
        fake_resp = mock.Mock(status_code=200)
        fake_resp.json.return_value = fake_ai_bundle

        with mock.patch.object(svc, "_fetch_osm_course", return_value=(us_course, [])), \
             mock.patch("server.app.requests.post", return_value=fake_resp) as post_mock:
            diag = {}
            bundle = svc.get_course_bundle("way/300710013", diag=diag)
            self.assertEqual(bundle["course"]["name"], "Holly Hills Country Club")
            self.assertEqual(diag["hole_src"], "ai_naip")
            self.assertEqual(post_mock.call_count, 1)
            self.assertEqual(post_mock.call_args.kwargs["headers"]["Authorization"], "Bearer secret")

        with mock.patch.object(svc, "_fetch_osm_course", return_value=(zim_course, [])), \
             mock.patch("server.app.requests.post") as post_mock:
            with self.assertRaises(LookupError):
                svc.get_course_bundle("relation/7653064")
            self.assertEqual(post_mock.call_count, 0)

    def test_persistent_stats_sync_survives_restarts_and_transient_errors(self):
        from server.stats_store import empty_raw_stats, merge_stats_delta

        remote_state = empty_raw_stats()

        def fake_post(url, json=None, headers=None, timeout=None):
            delta = (json or {}).get("delta")
            if delta:
                merge_stats_delta(remote_state, delta)
            resp = mock.Mock(status_code=200)
            resp.json.return_value = remote_state
            return resp

        # Container 1 records a course load, hits one transient flush failure, then succeeds.
        c1 = StatsCollector(sync_url="https://modal.example/sync", sync_token="tok", flush_interval_s=999.0)
        c1.record(
            "/v1/course", 200, 400, "garmin",
            {"cache": "miss", "hole_src": "synthesized", "maps_count": 18, "id": "way/1500801247"},
            {"id": "way/1500801247", "name": "San Golf Dai Lai", "holes": [{}] * 18},
        )
        with mock.patch("server.app.requests.post", side_effect=requests.ConnectionError("offline")):
            self.assertFalse(c1.flush())
        with mock.patch("server.app.requests.post", side_effect=fake_post):
            self.assertTrue(c1.flush())

        # Container 2 starts fresh after Render sleep/redeploy and records another load -> totals accumulate.
        c2 = StatsCollector(sync_url="https://modal.example/sync", sync_token="tok", flush_interval_s=999.0)
        c2.record(
            "/v1/course", 200, 200, "garmin",
            {"cache": "hit", "hole_src": "synthesized", "maps_count": 18, "id": "way/1500801247"},
            {"id": "way/1500801247", "name": "San Golf Dai Lai", "holes": [{}] * 18},
        )
        with mock.patch("server.app.requests.post", side_effect=fake_post):
            snap = c2.snapshot()
        self.assertTrue(snap["persistent"])
        self.assertTrue(snap["synced"])
        self.assertEqual(snap["endpoints"]["/v1/course"]["count"], 2)
        self.assertEqual(snap["top_courses"][0]["loads"], 2)
        self.assertEqual(snap["unique_courses_loaded"], 1)
        self.assertEqual(len(snap["daily"]), 1)

    def test_ping_counts_each_watch_once_a_day(self):
        from server.stats_store import (
            empty_raw_stats, format_users, merge_stats_delta, record_event_into,
        )

        day0 = 20800 * 86400
        a, b = "a" * 16, "b" * 16

        def ping(raw, uid, day, version="1.0.0"):
            diag = {}
            q = {"app": ["drp"], "id": [uid], "v": [version], "m": ["006-B3992-00"]}
            status, payload, _ = dispatch(self.service, self.limiter, "/v1/ping", q, "127.0.0.1", diag=diag)
            self.assertEqual(status, 200)
            record_event_into(raw, "/v1/ping", status, 1, "garmin", diag, payload, now_ts=day0 + day * 86400 + 60)

        total = empty_raw_stats(day0)
        del total["users"]  # stats saved before this feature existed
        first, second = empty_raw_stats(day0), empty_raw_stats(day0)
        ping(first, a, 0)
        ping(first, a, 0)
        ping(first, b, 0)
        ping(second, a, 1, "1.1.0")
        # Sent out of order, and one batch sent twice after a timeout.
        for delta in (second, first, first):
            merge_stats_delta(total, json.loads(json.dumps(delta)))

        users = format_users(total, {"006-B3992-00": "Forerunner 255"}, now_ts=day0 + 86400 + 120)["drp"]
        self.assertEqual((users["total"], users["today"], users["last_7_days"]), (2, 1, 2))
        self.assertEqual(list(users["daily"].values()), [{"active": 1, "new": 0}, {"active": 2, "new": 2}])
        self.assertEqual(users["versions"], {"1.0.0": 1, "1.1.0": 1})
        self.assertEqual(users["models"], {"Forerunner 255": 2})

        # Still counted in the total long after the per-day history is dropped.
        later = format_users(total, now_ts=day0 + 200 * 86400)["drp"]
        self.assertEqual((later["total"], later["last_30_days"], later["daily"]), (2, 0, {}))

        # OpenGolf's own request totals are untouched.
        self.assertEqual((total["daily"], total["clients"]), ({}, {}))

    def test_each_app_counts_its_own_watches(self):
        stats = StatsCollector()
        for app, uid in (("drp", "a" * 16), ("og", "a" * 16), ("og", "b" * 16)):
            diag = {}
            q = {"app": [app], "id": [uid], "v": ["3.1.1"], "m": ["006-B3992-00"]}
            status, payload, _ = dispatch(self.service, self.limiter, "/v1/ping", q, "127.0.0.1", diag=diag)
            self.assertEqual(status, 200)
            stats.record("/v1/ping", status, 1, "garmin", diag, payload)
        users = stats.snapshot()["users"]
        self.assertEqual({k: (u["name"], u["total"]) for k, u in users.items()},
                         {"drp": ("Driving Range Pro", 1), "og": ("OpenGolf", 2)})

    def test_ping_rejects_junk_and_never_shows_ids(self):
        good = {"app": ["drp"], "id": ["0123456789abcdef"], "v": ["1.0.0"], "m": ["006-B3992-00"]}
        for key, bad in (("app", "other"), ("id", ""), ("id", "bob@example.com"), ("id", "A" * 16), ("id", "a" * 16 + "\n")):
            status, _, _ = dispatch(self.service, self.limiter, "/v1/ping", {**good, key: [bad]}, "127.0.0.1")
            self.assertEqual(status, 400, (key, bad))

        diag = {}
        q = {**good, "v": ["<script>"], "m": ["x" * 99]}
        status, payload, _ = dispatch(self.service, self.limiter, "/v1/ping", q, "127.0.0.1", diag=diag)
        stats = StatsCollector()
        stats.record("/v1/ping", status, 1, "garmin", diag, payload)
        snap = json.dumps(stats.snapshot())
        log = format_request_log("/v1/ping", q, status, payload, 1, diag=diag)
        for text in (snap, log):
            self.assertNotIn("0123456789abcdef", text)
            self.assertNotIn("script", text)
        self.assertIn('"unknown": 1', snap)

    def test_user_list_is_capped_but_known_watches_still_count(self):
        from server import stats_store

        raw = stats_store.empty_raw_stats()
        with mock.patch.object(stats_store, "MAX_USERS_PER_APP", 2):
            for i, day in ((1, 10), (2, 10), (3, 10), (1, 11)):
                stats_store._merge_user(raw, "drp", f"{i:016x}", {"first": day, "days": [day], "v": "1", "m": "m"})
            users = stats_store.format_users(raw, now_ts=11 * 86400)["drp"]
        self.assertEqual((users["total"], users["today"], users["full"]), (2, 1, True))

    # Made-up course and numbers: bought data must never be committed to this public repo.
    PAID_OSM = {
        "tags": {"name": "Sample Creek Golf Club"},
        "bounds": {"minlat": 10.0, "minlon": 20.0, "maxlat": 10.02, "maxlon": 20.02},
        "boundary": {"type": "Polygon", "coordinates": [[[20, 10], [20.02, 10], [20.02, 10.02], [20, 10.02], [20, 10]]]},
    }

    @staticmethod
    def _gd_club(cid="full", name="Sample Creek", km=0.4, greens=18):
        return {"distance_km": km, "club": {"name": name, "courses": [
            {"id": cid, "course_name": name, "holes_count": 18, "greens_count": greens}]}}

    @classmethod
    def _gd_reply(cls, path, clubs, shift):
        if path == "/clubs":
            return {"data": clubs}
        if path.endswith("/greens"):
            greens = [{"hole": n, "lat": 10.001 + n * 0.001 + shift, "lon": 20.01} for n in range(1, 18)]
            return {"greens": greens + [{"hole": 18, "lat": None, "lon": None}]}
        return {"holes_count": 18, "par_men": [4] * 17 + [5], "index_men": list(range(1, 19)),
                "tees": [{"distances_m": None}, {"distances_m": [300] * 18}, {"distances_m": [366] * 18}]}

    @staticmethod
    def _ga_reply(path, clubs, shift):
        if path == "/courses":
            base = {"clubName": "Sample Creek", "distance": 0.4, "numHoles": 18, "hasGPS": 1}
            return {"apiRequestsLeft": "40", "courses": [
                {**base, "courseID": "short", "courseName": "JC", "numCoordinates": 54, "timestampUpdated": "9"},
                {**base, "courseID": "full", "courseName": "18-hole course", "numCoordinates": 90, "timestampUpdated": "1"}]}
        if path.startswith("/coordinates/"):
            pts = [{"poi": poi, "location": loc, "hole": n, "latitude": 10.001 + n * 0.001, "longitude": lon}
                   for n in range(1, 19)
                   for poi, loc, lon in ((1, 1, 20.0099), (1, 2, 20.01), (1, 3, 20.0101), (12, 2, 20.007), (11, 2, 20.0072))]
            return {"apiRequestsLeft": "39", "coordinates": pts}
        return {"apiRequestsLeft": "38", "numHoles": "18", "measure": "y", "parsMen": [4] * 18,
                "indexesMen": list(range(1, 19)), "tees": [{f"length{n}": 400 for n in range(1, 19)}]}

    def _paid_service(self, store, clubs=None, shift=0.0, vendor="GolfData", fail=(), left="50", **kw):
        from server import paid_courses

        kind = getattr(paid_courses, vendor)
        reply = self._gd_reply if vendor == "GolfData" else self._ga_reply
        calls = []

        def fake_get(url, params=None, headers=None, **rest):
            path = url.replace(kind.url, "")
            calls.append(path)
            self.assertFalse(rest.get("allow_redirects", True))
            bad = path in fail
            resp = mock.Mock(status_code=500 if bad else 200, headers={"X-Quota-Remaining": left})
            resp.json.return_value = reply(path, clubs or [self._gd_club()], shift)
            return resp

        paid = paid_courses.PaidCourses(kind("secret-key", "test"), store, **kw)
        svc = CourseService(cache_dir=tempfile.mkdtemp(dir=self.tmp.name), ai_url="", paid=paid)
        svc._fetch_osm_course = lambda *a, **k: (dict(self.PAID_OSM), [])
        return svc, calls, mock.patch("server.paid_courses.requests.get", side_effect=fake_get)

    def _load(self, svc, patched, osm_id="way/1", who="127.0.0.1"):
        diag = {}
        with patched:
            status, payload, age = dispatch(svc, self.limiter, "/v1/course", {"id": [osm_id]}, who, diag=diag)
        return status, payload, diag, age

    def _store(self, name="paid"):
        from server.paid_courses import DirStore

        return DirStore(os.path.join(self.tmp.name, name))

    def test_paid_course_is_bought_once_and_kept(self):
        store = self._store()
        svc, calls, patched = self._paid_service(store)
        status, course, diag, age = self._load(svc, patched)
        self.assertEqual((status, diag["paid"], diag["hole_src"], age), (200, "bought", "golfdata", 0))
        self.assertEqual(calls, ["/clubs", "/courses/full/greens", "/courses/full"])
        self.assertEqual((course["name"], course["src"], course["hasMaps"]), ("Sample Creek Golf Club", "golfdata.io", False))
        self.assertEqual(course["holes"][1], {"n": 2, "par": 4, "len": 366, "hcp": 2, "m": [10003000, 20010000]})
        # A hole whose green isn't known stays on the card, without distances.
        self.assertEqual(course["holes"][17], {"n": 18, "par": 5, "len": 366, "hcp": 18})

        # No tees, so hole 1 is said to start by the last greens (the 18th isn't known here).
        self.assertEqual((course["holes"][0]["tee"], "tee2" in course["holes"][0]), ([10010000, 20010000], False))

        # A restarted server with an empty cache finds it in the store and pays nothing.
        svc, calls, patched = self._paid_service(store)
        status, again, diag, _ = self._load(svc, patched)
        self.assertEqual((status, again, diag["paid"], calls), (200, course, "saved", []))

    @staticmethod
    def _osm_holes(count):
        """OSM hole lines numbered from 1, inside PAID_OSM's outline."""
        return [{"type": "way", "id": n, "tags": {"golf": "hole", "ref": str(n), "par": "4"},
                 "geometry": [{"lat": 10.0005 + n * 0.001, "lon": 20.005}, {"lat": 10.0005 + n * 0.001, "lon": 20.008}]}
                for n in range(1, count + 1)]

    def _load_partial(self, store, count, **kw):
        svc, calls, patched = self._paid_service(store, **kw)
        svc._fetch_osm_course = lambda *a, **k: (dict(self.PAID_OSM), self._osm_holes(count))
        status, course, diag, _ = self._load(svc, patched)
        self.assertEqual(status, 200)
        return svc, course, diag, calls

    def test_partly_mapped_course_is_replaced_whole_by_the_paid_one(self):
        store = self._store()
        _, course, diag, calls = self._load_partial(store, 4)
        self.assertEqual((len(course["holes"]), course["src"], diag["hole_src"], diag["paid"]), (18, "golfdata.io", "golfdata", "bought"))
        self.assertEqual(calls, ["/clubs", "/courses/full/greens", "/courses/full"])
        _, again, diag, calls = self._load_partial(store, 4)
        self.assertEqual((again, diag["paid"], calls), (course, "saved", []))
        # Once OpenStreetMap has most of the holes, its own version is used again.
        _, course, diag, _ = self._load_partial(store, 9)
        self.assertEqual((len(course["holes"]), diag["hole_src"], "paid" in diag), (9, "numbered", False))

    def test_partly_mapped_course_is_kept_when_replacing_it_is_not_worth_it(self):
        nine = [self._gd_club(greens=9)]
        nine[0]["club"]["courses"][0]["holes_count"] = 9
        for label, count, clubs, spent in (("7 of 9", 7, nine, ["/clubs"]), ("unlisted", 4, [self._gd_club(name="Other", km=3.0)], ["/clubs"]),
                                           ("nine-hole course", 9, None, [])):
            _, course, diag, calls = self._load_partial(self._store(label), count, clubs=clubs)
            self.assertEqual((label, len(course["holes"]), diag["hole_src"], calls), (label, count, "numbered", spent))

    def test_single_hole_drawn_as_a_course_is_never_looked_up(self):
        from server.paid_courses import may_be_partial

        tiny = {"bounds": {"minlat": 10.0, "minlon": 20.0, "maxlat": 10.003, "maxlon": 20.002}}
        self.assertEqual([may_be_partial(c, n) for c, n in ((tiny, 1), (self.PAID_OSM, 1), (self.PAID_OSM, 9))], [False, True, False])

    def test_partly_mapped_course_is_checked_again_soon_after_a_failure(self):
        for fail, soon in ((("/clubs",), True), ((), False)):
            svc, course, _, _ = self._load_partial(self._store(str(soon)), 4, fail=fail)
            self.assertEqual(len(course["holes"]), 4 if soon else 18)
            left = svc.course_ttl_s - (time.time() - os.stat(svc._course_cache_path("way/1")).st_mtime)
            self.assertEqual(left < 3700, soon)

    def test_paid_misses_cost_little_and_are_remembered(self):
        cases = {
            "not listed": ([self._gd_club(name="Other Place", km=3.0)], 0.0, ["/clubs"]),
            "no greens": ([self._gd_club(greens=0)], 0.0, ["/clubs"]),
            "greens somewhere else": (None, 1.0, ["/clubs", "/courses/full/greens"]),
        }
        for label, (clubs, shift, expected) in cases.items():
            store = self._store(label)
            for want in (expected, []):
                svc, calls, patched = self._paid_service(store, clubs, shift)
                self.assertEqual((label, self._load(svc, patched)[0], calls), (label, 404, want))

    def test_paid_course_finishes_a_half_bought_course(self):
        store = self._store()
        svc, _, patched = self._paid_service(store, fail=("/courses/full",))
        self.assertEqual(self._load(svc, patched)[0], 404)
        svc, calls, patched = self._paid_service(store)
        self.assertEqual((self._load(svc, patched)[0], calls), (200, ["/courses/full"]))

    def test_paid_buys_nothing_without_a_store_or_over_the_limit(self):
        from server import paid_courses

        class Down:
            def get(self, osm_id):
                raise paid_courses.StoreError("offline")

        svc, calls, patched = self._paid_service(Down())
        self.assertEqual((self._load(svc, patched)[0], calls), (404, []))

        svc, calls, patched = self._paid_service(self._store("a"), max_new_per_day=1)
        self.assertEqual([self._load(svc, patched, f"way/{n}")[0] for n in (1, 2)], [200, 404])
        self.assertEqual(len(calls), 4)  # the second course got only the free search

        svc, calls, patched = self._paid_service(self._store("b"), left="1")
        self.assertEqual((self._load(svc, patched)[0], calls), (404, ["/clubs"]))

    def test_paid_courses_cannot_be_copied_in_bulk(self):
        svc, _, patched = self._paid_service(self._store(), max_new_per_day=99)
        svc.paid_limit._most = 2
        got = [self._load(svc, patched, f"way/{n}")[0] for n in (1, 2, 3, 1)]
        self.assertEqual(got, [200, 200, 429, 200])
        self.assertEqual(self._load(svc, patched, "way/3", who="10.0.0.9")[0], 200)

    def test_paid_settings(self):
        from server.paid_courses import from_env

        ai = "https://w--app-golfextractorservice-extract.modal.run"
        self.assertIsNone(from_env({}, ai, "t", "test"))
        # Without permanent storage every restart would pay again.
        self.assertIsNone(from_env({"OPENGOLF_GOLFDATA_KEY": "k"}, "", "", "test"))
        # A golfapi.io key on its own doesn't switch golfapi.io on.
        self.assertIsNone(from_env({"OPENGOLF_GOLFAPI_KEY": "k"}, ai, "t", "test"))
        paid = from_env({"OPENGOLF_GOLFDATA_KEY": "k"}, ai, "t", "test")
        self.assertEqual((paid.vendor.name, paid._store.url), ("golfdata", "https://w--app-paidcourses-sync.modal.run"))
        paid = from_env({"OPENGOLF_GOLFAPI_KEY": "k", "OPENGOLF_PAID_PROVIDER": "golfapi"}, ai, "t", "test")
        self.assertEqual(paid.vendor.name, "golfapi")

    def test_paid_errors_never_show_the_key(self):
        store = self._store()
        svc, _, _ = self._paid_service(store)
        boom = mock.patch("server.paid_courses.requests.get", side_effect=requests.ConnectionError("Bearer secret-key refused"))
        with mock.patch("builtins.print") as out:
            status, payload, _, _ = self._load(svc, boom)
        self.assertEqual(status, 404)
        self.assertNotIn("secret-key", json.dumps(payload) + str(out.call_args_list))
        self.assertIsNone(store.get("way/1"))  # a failed call isn't recorded as "they don't have it"

    def test_golfapi_still_works_when_switched_on(self):
        store = self._store()
        svc, calls, patched = self._paid_service(store, vendor="GolfApi")
        status, course, diag, _ = self._load(svc, patched)
        self.assertEqual((status, diag["paid"], calls), (200, "bought", ["/courses", "/coordinates/full", "/courses/full"]))
        self.assertEqual(course["holes"][1], {
            "n": 2, "par": 4, "len": 366, "hcp": 2, "tee": [10003000, 20007000], "tee2": [10003000, 20007200],
            "f": [10003000, 20009900], "m": [10003000, 20010000], "b": [10003000, 20010100],
        })
        # Courses bought from one service aren't served once the other is in use.
        svc, _, patched = self._paid_service(store)
        self.assertEqual(self._load(svc, patched)[1]["src"], "golfdata.io")

    def test_paid_picks_the_right_listing(self):
        from server.paid_courses import pick_course

        def listing(cid, club, km, course="18-hole course", greens=18):
            return {"id": cid, "club": club, "course": course, "km": km, "holes": 18, "greens": greens,
                    "has_tees": False, "updated": 0.0}

        combos = [listing("aa", "Tan Son Nhat Golf Course", 0.1, "A + A"), listing("ab", "Tan Son Nhat Golf Course", 0.1, "A + B")]
        self.assertEqual(pick_course("Sân golf Tân Sơn Nhất", combos)["id"], "ab")
        self.assertEqual(pick_course("涛景高尔夫度假村", [listing("near", "Lakefront", 0.4)])["id"], "near")
        self.assertIsNone(pick_course("涛景高尔夫度假村", [listing("far", "Lakefront", 1.4)]))
        neighbours = [listing("other", "Palm Meadows", 0.3), listing("mine", "Meadow Park Golf Course", 1.2)]
        self.assertEqual(pick_course("Meadow Park Golf Course", neighbours)["id"], "mine")
        joined = [listing("other", "Closer Club", 0.1), listing("mine", "Magaliespark Country Club", 2.0)]
        self.assertEqual(pick_course("Magalies Park", joined)["id"], "mine")
        self.assertIsNone(pick_course("Sample Creek", [listing("few", "Sample Creek", 0.1, greens=9)]))

    def test_boundary_polygon_excludes_leaked_neighboring_course_holes(self):
        # Course polygon covers lon [145.040..145.046]; a neighboring course hole at lon 145.050
        # falls inside the padded rectangular bbox but outside the polygon and must be excluded.
        course = {
            "type": "way",
            "id": 182809847,
            "tags": {"name": "Cheltenham Golf Club"},
            "bounds": {"minlat": -37.975, "minlon": 145.040, "maxlat": -37.968, "maxlon": 145.052},
            "boundary": {
                "type": "Polygon",
                "coordinates": [[
                    [145.040, -37.975], [145.046, -37.975],
                    [145.046, -37.968], [145.040, -37.968],
                    [145.040, -37.975],
                ]],
            },
        }
        feats = [
            # Leaked neighbor hole #1 and #18 outside boundary polygon (placed first!)
            {
                "type": "way", "id": 10, "tags": {"golf": "hole", "ref": "1", "par": "5"},
                "geometry": [{"lat": -37.974, "lon": 145.050}, {"lat": -37.970, "lon": 145.050}],
            },
            {
                "type": "way", "id": 11, "tags": {"golf": "hole", "ref": "18", "par": "5"},
                "geometry": [{"lat": -37.974, "lon": 145.051}, {"lat": -37.970, "lon": 145.051}],
            },
            # Real hole #1 + green inside Cheltenham boundary
            {
                "type": "way", "id": 20, "tags": {"golf": "hole", "ref": "1", "par": "4"},
                "geometry": [{"lat": -37.974, "lon": 145.043}, {"lat": -37.971, "lon": 145.043}],
            },
            {
                "type": "way", "id": 21, "tags": {"golf": "green"},
                "geometry": [
                    {"lat": -37.9711, "lon": 145.0429}, {"lat": -37.9711, "lon": 145.0431},
                    {"lat": -37.9709, "lon": 145.0431}, {"lat": -37.9709, "lon": 145.0429},
                    {"lat": -37.9711, "lon": 145.0429},
                ],
            },
        ]
        bundle = CourseService.build_bundle("way/182809847", course, feats)
        holes = bundle["course"]["holes"]
        self.assertEqual([h["n"] for h in holes], [1])
        self.assertEqual(holes[0]["par"], 4)  # real Cheltenham hole, not neighbor's par 5
        self.assertIn("1", bundle["maps"])

    def test_search_candidates_avoid_duplicate_golf_and_clean_addresses(self):
        c1 = CourseService._search_candidates("Holly Hills Municipal Golf Course")
        self.assertEqual(c1[0], "Holly Hills Municipal Golf Course")
        self.assertFalse(any(c.lower().endswith("golf course golf") for c in c1))

        c2 = CourseService._search_candidates("TimberCreek Golf Club, 9650")
        self.assertEqual(c2[0], "TimberCreek Golf Club, 9650")
        self.assertIn("Timber Creek Golf Club", c2)

        c3 = CourseService._search_candidates("Pebble Beach")
        self.assertEqual(c3[0], "Pebble Beach golf")

    def test_synthesize_holes_from_greens_without_hole_ways(self):
        # Courses mapped with greens/fairways/tees but no golf=hole ways should still build valid holes + maps.
        fake_course = {
            "type": "relation",
            "id": 999999,
            "tags": {"name": "Green Only Links"},
            "bounds": {"minlat": 30.660, "minlon": -87.870, "maxlat": 30.670, "maxlon": -87.860},
        }
        feats = [
            {
                "type": "way", "id": 1, "tags": {"golf": "tee"},
                "geometry": [
                    {"lat": 30.6610, "lon": -87.8650}, {"lat": 30.6610, "lon": -87.8649},
                    {"lat": 30.6611, "lon": -87.8649}, {"lat": 30.6611, "lon": -87.8650},
                    {"lat": 30.6610, "lon": -87.8650},
                ],
            },
            {
                "type": "way", "id": 2, "tags": {"golf": "fairway"},
                "geometry": [
                    {"lat": 30.6615, "lon": -87.8652}, {"lat": 30.6615, "lon": -87.8647},
                    {"lat": 30.6640, "lon": -87.8647}, {"lat": 30.6640, "lon": -87.8652},
                    {"lat": 30.6615, "lon": -87.8652},
                ],
            },
            {
                "type": "way", "id": 3, "tags": {"golf": "green"},
                "geometry": [
                    {"lat": 30.6641, "lon": -87.8651}, {"lat": 30.6641, "lon": -87.8648},
                    {"lat": 30.6643, "lon": -87.8648}, {"lat": 30.6643, "lon": -87.8651},
                    {"lat": 30.6641, "lon": -87.8651},
                ],
            },
        ]
        bundle = CourseService.build_bundle("relation/999999", fake_course, feats)
        self.assertEqual(len(bundle["course"]["holes"]), 1)
        h = bundle["course"]["holes"][0]
        self.assertEqual(h["n"], 1)
        self.assertIn("f", h)
        self.assertIn("m", h)
        self.assertIn("b", h)
        self.assertGreater(h["len"], 250)
        self.assertTrue(bundle["course"]["hasMaps"])
        self.assertIn("1", bundle["maps"])

    @staticmethod
    def _greenless_course(n_holes, backwards=(), refs=None):
        """Holes ~330 m long running up and down side by side, with no greens or tees mapped."""
        feats = []
        for i in range(1, n_holes + 1):
            lon = 151.0 + i * 0.0006
            pts = [{"lat": -34.0000, "lon": lon}, {"lat": -33.9970, "lon": lon}]
            if i % 2 == 0:
                pts.reverse()
            if i in backwards:
                pts.reverse()
            ref = str(refs[i - 1] if refs else i)
            feats.append({"type": "way", "id": i, "tags": {"golf": "hole", "ref": ref}, "geometry": pts})
        course = {
            "type": "way", "id": 1, "tags": {"name": "Greenless"},
            "bounds": {"minlat": -34.001, "minlon": 151.0, "maxlat": -33.996, "maxlon": 151.02},
        }
        return course, feats

    def test_holes_without_greens_use_line_end_as_middle(self):
        course, feats = self._greenless_course(9)
        bundle = CourseService.build_bundle("way/1", course, feats)
        holes = bundle["course"]["holes"]
        self.assertEqual(len(holes), 9)
        for h in holes:
            up = h["n"] % 2 == 1
            self.assertAlmostEqual(h["m"][0], -33997000 if up else -34000000, delta=3)
            self.assertAlmostEqual(h["tee"][0], -34000000 if up else -33997000, delta=3)
            # The green's size is unknown, so no made-up front/back or map.
            self.assertNotIn("f", h)
            self.assertNotIn("b", h)
        self.assertFalse(bundle["course"]["hasMaps"])

    def test_greenless_holes_drawn_backwards_are_reversed_by_routing(self):
        expected = CourseService.build_bundle("way/1", *self._greenless_course(9))["course"]["holes"]
        for backwards in ((1,), (5,), (9,), (3, 4), (2, 6, 8)):
            with self.subTest(backwards=backwards):
                got = CourseService.build_bundle("way/1", *self._greenless_course(9, backwards))["course"]["holes"]
                self.assertEqual([(h["tee"], h["m"]) for h in got], [(h["tee"], h["m"]) for h in expected])

    def test_greenless_hole_ending_on_the_next_tee_is_not_reversed(self):
        course, feats = self._greenless_course(3)
        expected = CourseService.build_bundle("way/1", course, feats)["course"]["holes"]
        for i, pt in enumerate(feats[1]["geometry"]):  # tee boxes under both ends of hole 2
            box = [(-1, -1), (-1, 1), (1, 1), (1, -1), (-1, -1)]
            feats.append({
                "type": "way", "id": 100 + i, "tags": {"golf": "tee"},
                "geometry": [{"lat": pt["lat"] + y * 5e-5, "lon": pt["lon"] + x * 5e-5} for y, x in box],
            })
        got = CourseService.build_bundle("way/1", course, feats)["course"]["holes"]
        self.assertEqual([h["m"] for h in got], [h["m"] for h in expected])

    def test_repeated_hole_numbers_are_not_rerouted(self):
        course, feats = self._greenless_course(4, backwards=(2,), refs=[1, 2, 2, 3])
        holes = CourseService.build_bundle("way/1", course, feats)["course"]["holes"]
        h2 = next(h for h in holes if h["n"] == 2)
        self.assertAlmostEqual(h2["tee"][0], -34000000, delta=3)  # left as drawn

    def test_build_bundle_and_http_endpoints_from_real_osm_fixture(self):
        if not os.path.exists(BURNS_RAW):
            self.skipTest("burns_raw.json fixture not present")
        with open(BURNS_RAW, "r", encoding="utf-8") as fh:
            raw_feats = json.load(fh)
        fake_course = {
            "type": "relation",
            "id": 4180856,
            "tags": {"name": "Belconnen Golf Course"},
            "bounds": {"minlat": -35.230, "minlon": 148.997, "maxlat": -35.217, "maxlon": 149.007},
        }

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.service, self.limiter))
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            with mock.patch.object(self.service, "_fetch_osm_course", return_value=(fake_course, raw_feats)) as fetch:
                r = requests.get(f"http://127.0.0.1:{port}/v1/course", params={"id": "relation/4180856"}, timeout=30)
                self.assertEqual(r.status_code, 200)
                self.assertLess(len(r.content), 6000)  # compact watch-safe payload
                course = r.json()
                self.assertEqual(course["id"], "relation/4180856")
                self.assertEqual(course["name"], "Belconnen Golf Course")
                self.assertTrue(course["hasMaps"])
                self.assertEqual(len(course["holes"]), 18)
                for h in course["holes"]:
                    self.assertIn("tee", h)
                    self.assertIn("m", h)
                    self.assertNotIn("map", h)  # maps served separately via /v1/hole

                # Second request + per-hole map request must hit disk cache, not upstream.
                r_hole = requests.get(
                    f"http://127.0.0.1:{port}/v1/hole",
                    params={"id": "relation/4180856", "n": "1"},
                    timeout=5,
                )
                self.assertEqual(r_hole.status_code, 200)
                self.assertLess(len(r_hole.content), 5000)
                hole_map = r_hole.json()
                self.assertIn("views", hole_map)
                self.assertGreaterEqual(len(hole_map["views"]), 1)
                self.assertEqual(fetch.call_count, 1)

                r_missing = requests.get(
                    f"http://127.0.0.1:{port}/v1/hole",
                    params={"id": "relation/4180856", "n": "99"},
                    timeout=5,
                )
                self.assertEqual(r_missing.status_code, 404)
        finally:
            httpd.shutdown()
            httpd.server_close()


class TestLookupBackup(unittest.TestCase):
    """Nominatim sometimes answers 200 with a web page, and Overpass can be down at the same time."""

    def reply(self, status, data):
        r = mock.Mock(status_code=status)
        r.json = mock.Mock(side_effect=data) if isinstance(data, Exception) else mock.Mock(return_value=data)
        return r

    def fetch(self, full):
        nodes = [{"type": "node", "id": i, "lat": a, "lon": b}
                 for i, (a, b) in enumerate([(-38.0, 146.0), (-38.0, 146.01), (-37.99, 146.01), (-37.99, 146.0)], 1)]
        way = {"type": "way", "id": 5, "nodes": [1, 2, 3, 4, 1], "tags": {"leisure": "golf_course", "name": "Sample"}}
        hole = {"type": "way", "id": 6, "nodes": [1, 3], "tags": {"golf": "hole", "ref": "1"}}

        def get(url, **_):
            if "nominatim" in url:
                return self.reply(200, requests.exceptions.JSONDecodeError("Expecting value", "\n<html>", 1))
            if url.endswith("/way/5/full.json"):
                return self.reply(full, {"elements": nodes + [way]})
            return self.reply(200, {"elements": nodes + [way, hole]})

        diag = {}
        svc = CourseService(cache_dir=tempfile.mkdtemp(), ai_url="")
        with mock.patch("requests.get", side_effect=get), \
                mock.patch("server.app.overpass_fast", side_effect=RuntimeError("All Overpass mirrors failed")):
            return svc._fetch_osm_course("way", "5", diag=diag), diag

    def test_course_is_found_through_the_main_api(self):
        (course, feats), diag = self.fetch(200)
        self.assertEqual((course["tags"]["name"], diag["lookup_src"]), ("Sample", "osm_api"))
        self.assertEqual(course["bounds"], {"minlat": -38.0, "minlon": 146.0, "maxlat": -37.99, "maxlon": 146.01})
        self.assertEqual(course["boundary"]["coordinates"][0][0][1], [146.01, -38.0])    # lon first
        self.assertEqual([f["id"] for f in feats], [6])

    def test_overpass_is_still_the_last_resort(self):
        with self.assertRaises(RuntimeError):
            self.fetch(404)


class TestDrawnShapes(unittest.TestCase):
    """Holes that are only a line on OpenStreetMap get shapes drawn from satellite photos."""

    LINE = [(-38.0, 146.0), (-37.998, 146.0), (-37.9965, 146.0005)]    # about 390 m, tee first

    @staticmethod
    def way(i, tags, ring):
        geometry = [{"lat": a, "lon": b} for a, b in ring]
        lats, lons = [a for a, _ in ring], [b for _, b in ring]
        return {"type": "way", "id": i, "tags": tags, "geometry": geometry,
                "bounds": {"minlat": min(lats), "maxlat": max(lats), "minlon": min(lons), "maxlon": max(lons)}}

    @staticmethod
    def square(at, half=0.0001):
        a, b = at
        return [(a - half, b - half), (a - half, b + half), (a + half, b + half), (a + half, b - half), (a - half, b - half)]

    def hole(self, line=None, ref="6"):
        return self.way(1, {"golf": "hole", "ref": ref, "par": "4"}, line or self.LINE)

    def add(self, feats, holes=None):
        shapes = {"n": 6, "green": self.square(self.LINE[-1])[:4], "tee": self.square(self.LINE[0], 0.00004)[:4],
                  "fairway": [(-37.999, 145.9999), (-37.999, 146.0001), (-37.9967, 146.0005), (-37.9967, 146.0003)]}
        with mock.patch("server.drawn._load", return_value={"src": "photos", "holes": holes or [shapes]}):
            return drawn.add_missing("way/1", feats)

    def kinds(self, feats):
        return sorted(f["tags"]["golf"] for f in feats if "estimated" in f["tags"])

    def test_line_only_hole_gets_a_map_but_no_front_or_back(self):
        feats, credit = self.add([self.hole()])
        self.assertEqual((self.kinds(feats), credit), (["fairway", "green", "tee"], "photos"))
        course = {"tags": {"name": "Sample"}, "bounds": {"minlat": -38.001, "maxlat": -37.995, "minlon": 145.998, "maxlon": 146.002}}
        before = CourseService.build_bundle("way/1", course, [self.hole()])
        diag = {}
        after = CourseService.build_bundle("way/1", course, feats, diag=diag)
        self.assertEqual((list(before["maps"]), list(after["maps"])), ([], ["6"]))
        a, b = before["course"]["holes"][0], after["course"]["holes"][0]
        self.assertNotIn("f", b)
        self.assertEqual((a["par"], a["len"], a["tee"]), (b["par"], b["len"], b["tee"]))
        self.assertTrue(all(abs(x - y) <= 2 for x, y in zip(a["m"], b["m"])))
        self.assertIn("h=1,g=0,t=0,f=0", diag["tag_summary"])    # still what OpenStreetMap has

    def test_drawn_fairway_goes_to_its_own_hole_even_far_from_the_line(self):
        away = [(-37.999, 146.0006), (-37.999, 146.0009), (-37.9972, 146.0009), (-37.9972, 146.0006)]     # 40 m to the side
        course = {"tags": {"name": "Sample"}, "bounds": {"minlat": -38.001, "maxlat": -37.995, "minlon": 145.998, "maxlon": 146.002}}
        green = {"n": 6, "green": self.square(self.LINE[-1])[:4]}
        strip, bent = [CourseService.build_bundle("way/1", course, self.add([self.hole()], [h])[0])["maps"]["6"]
                       for h in (green, {**green, "fairway": away})]
        self.assertNotEqual(strip, bent)
        other = CourseService.build_bundle("way/1", course, self.add([self.hole()], [green, {"n": 7, "fairway": away}])[0])
        self.assertEqual(other["maps"]["6"], strip)

    def test_anything_mapped_on_openstreetmap_wins(self):
        green = self.way(2, {"golf": "green"}, self.square(self.LINE[-1], 0.00012))
        fairway = self.way(3, {"golf": "fairway"}, [(-37.9992, 145.9998), (-37.9992, 146.0002), (-37.9966, 146.0007), (-37.9966, 146.0002)])
        self.assertEqual(self.kinds(self.add([self.hole(), green])[0]), ["fairway", "tee"])
        self.assertEqual(self.kinds(self.add([self.hole(), green, fairway])[0]), ["tee"])
        tee = self.way(4, {"golf": "tee"}, self.square(self.LINE[0], 0.00005))
        feats = [self.hole(), green, fairway, tee]
        self.assertEqual(self.add(feats), (feats, None))

    def test_nothing_is_drawn_for_a_line_that_moved_or_went_away(self):
        moved = [(a + 0.001, b) for a, b in self.LINE]
        self.assertNotIn("green", self.kinds(self.add([self.hole(moved)])[0]))
        self.assertNotIn("green", self.kinds(self.add([self.hole(self.LINE[::-1])])[0]))
        self.assertEqual(self.add([self.hole(ref="7")])[1], None)
        self.assertEqual(drawn.add_missing("way/2", [self.hole()]), ([self.hole()], None))

    def test_card_par_and_ponds_fill_in_only_what_openstreetmap_lacks(self):
        pond = self.square((-37.998, 146.0006), 0.0001)[:4]
        d = {"src": "photos", "holes": [{"n": 6, "par": 5}], "water": [pond]}
        no_par = self.way(1, {"golf": "hole", "ref": "6"}, self.LINE)
        course = {"tags": {"name": "Sample"}, "bounds": {"minlat": -38.001, "maxlat": -37.995, "minlon": 145.998, "maxlon": 146.002}}

        def run(feats):
            with mock.patch("server.drawn._load", return_value=d):
                out, credit = drawn.add_missing("way/1", feats)
            hole = CourseService.build_bundle("way/1", course, out)["course"]["holes"][0]
            return hole["par"], self.kinds(out), credit

        self.assertEqual(run([no_par]), (5, ["water_hazard"], "photos"))
        self.assertEqual(no_par["tags"], {"golf": "hole", "ref": "6"})       # the caller's copy is left alone
        self.assertEqual(run([self.hole()])[0], 4)                           # OpenStreetMap's own par wins
        for tags in ({"natural": "water"}, {"golf": "water_hazard", "natural": "water"}):
            lake = self.way(2, tags, self.square((-37.998, 146.0007), 0.0004))
            self.assertEqual(run([no_par, lake]), (5, [], None))
        with mock.patch("server.drawn._load", return_value=d):
            self.assertEqual(drawn.add_missing("way/1", [self.way(3, {"golf": "bunker"}, pond)])[1], None)

    def test_every_file_in_the_folder_is_usable(self):
        for name in os.listdir(drawn.FOLDER):
            with open(os.path.join(drawn.FOLDER, name), encoding="utf-8") as f:
                d = json.load(f)
            self.assertEqual(d["id"].replace("/", "_") + ".json", name)
            self.assertTrue(d["src"])
            self.assertEqual(len({h["n"] for h in d["holes"]}), len(d["holes"]))
            for h in d["holes"]:
                self.assertTrue(set(h) <= {"n", "par", "green", "tee", "fairway"})
                self.assertIn(h.get("par", 4), (3, 4, 5))
                self.assertTrue(all(len(r) >= 4 for k, r in h.items() if k not in ("n", "par")))
            self.assertTrue(all(len(r) >= 4 for r in d.get("water", [])))


if __name__ == "__main__":
    unittest.main()
