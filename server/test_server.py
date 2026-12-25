#!/usr/bin/env python3
"""Unit and HTTP integration tests for the OpenGolf Course API server."""
import json
import os
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest import mock

import requests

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


if __name__ == "__main__":
    unittest.main()
