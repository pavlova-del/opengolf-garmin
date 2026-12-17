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

from server.app import CourseService, RateLimiter, dispatch, format_request_log, make_handler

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
            {"courses": [{"id": "way/1"}, {"id": "way/2"}]},
            125,
        )
        self.assertIn("GET /v1/nearby status=200 ms=125 results=2", nearby_line)
        self.assertNotIn("-35.22", nearby_line)
        self.assertNotIn("149.00", nearby_line)

        course_line = format_request_log(
            "/v1/course",
            {"id": ["relation/4180856"]},
            200,
            {"name": "Belconnen Golf Course", "holes": [{}] * 18, "hasMaps": True},
            410,
        )
        self.assertIn("id=relation/4180856", course_line)
        self.assertIn("name='Belconnen Golf Course'", course_line)
        self.assertIn("holes=18 maps=True", course_line)

        err_line = format_request_log("/v1/course", {"id": ["way/999"]}, 404, {"error": "Not found"}, 88)
        self.assertIn("status=404", err_line)
        self.assertIn("err='Not found'", err_line)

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
