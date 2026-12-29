import Toybox.Application;
import Toybox.Lang;
import Toybox.System;
import Toybox.Test;

//! Build a compact 3-hole in-memory Course fixture (no bundled resources needed).
function makeTestCourseData(id as String, name as String) as Dictionary {
    return {
        "id" => id,
        "name" => name,
        "src" => "OpenStreetMap contributors (ODbL)",
        "hasMaps" => true,
        "holes" => [
            {
                "n" => 1, "par" => 5, "len" => 461,
                "tee" => [-35228278, 149002048],
                "tee2" => [-35227463, 149001581],
                "f" => [-35224442, 149000618],
                "m" => [-35224353, 149000606],
                "b" => [-35224254, 149000592]
            },
            {
                "n" => 2, "par" => 4, "len" => 308,
                "tee" => [-35225721, 148999514],
                "tee2" => [-35224827, 148999394],
                "f" => [-35223101, 148999145],
                "m" => [-35222970, 148999125],
                "b" => [-35222849, 148999106]
            },
            {
                "n" => 3, "par" => 3, "len" => 138,
                "tee" => [-35223490, 148997827],
                "tee2" => [-35223090, 148998029],
                "f" => [-35222439, 148998356],
                "m" => [-35222344, 148998404],
                "b" => [-35222259, 148998446]
            }
        ]
    } as Dictionary;
}

//! Sample canonical 260x260 hole map matching hole 1 of the test fixture.
function makeTestHoleMapData() as Dictionary {
    return {
        "o" => [-35228278, 149002048],
        "u" => [-2874, 9578],
        "m" => [0, 456],
        "line" => [0, 0, -37, 250, 0, 455],
        "views" => [
            {
                "s0" => 0,
                "k" => [921, 419],
                "c" => [-18, 230],
                "lab" => [45, 132, 215, 132],
                "shapes" => [
                    [MAP_GREEN, 149, 31, 154, 32, 155, 33, 148, 38, 139, 39, 142, 34]
                ]
            },
            {
                "s0" => 241,
                "k" => [971, 794],
                "c" => [-18, 353],
                "lab" => [53, 150, 207, 150],
                "shapes" => [
                    [MAP_GREEN, 148, 40, 156, 42, 155, 49, 145, 57, 138, 56, 143, 45]
                ]
            }
        ]
    } as Dictionary;
}

(:test)
function testDistanceMatchesKnownLength(logger as Logger) as Boolean {
    var course = new $.Course($.makeTestCourseData("test/1", "Test Course"), -1);
    var tee = course.point(0, "tee") as Array<Number>;
    var pos = [tee[0] * E6_TO_RAD, tee[1] * E6_TO_RAD] as Array<Double>;
    var d = $.distanceTo(pos, course.point(0, "m")) as Number;
    var f = $.distanceTo(pos, course.point(0, "f")) as Number;
    var b = $.distanceTo(pos, course.point(0, "b")) as Number;
    logger.debug("hole 1 tee to F/M/B: " + f + "/" + d + "/" + b);
    return d >= 452 && d <= 460 && f < d && d < b && $.distanceTo(pos, tee) == 0;
}

(:test)
function testTotals(logger as Logger) as Boolean {
    var pars = [4, 3, 5];
    var scores = [[4, 2, FW_HIT, 0], [4, 1, FW_NA, 1], null] as Array<Array<Number>?>;
    var t = $.totals(pars, scores);
    var keys = [:thru, :strokes, :par, :putts, :penalties, :fwHit, :fwChances, :gir] as Array<Symbol>;
    var want = [2, 8, 7, 3, 1, 1, 1, 1];
    for (var k = 0; k < keys.size(); k++) {
        if (t[keys[k]] != want[k]) {
            logger.error(keys[k].toString() + ": got " + t[keys[k]] + ", want " + want[k]);
            return false;
        }
    }
    return $.toParString(1).equals("+1") && $.toParString(0).equals("E") && $.toParString(-2).equals("-2");
}

(:test)
function testHoleMapMultiScreenScaling(logger as Logger) as Boolean {
    var course = new $.Course($.makeTestCourseData("test/1", "Test Course"), -1);
    var mapData = $.makeTestHoleMapData();
    var tee = course.point(0, "tee") as Array<Number>;
    var mid = course.point(0, "m") as Array<Number>;
    var sizes = [218, 260, 390, 454];
    for (var s = 0; s < sizes.size(); s++) {
        var sz = sizes[s];
        var map = new $.HoleMap(course.id, 0, mapData, false, sz, sz);
        var t = map.toLocal([tee[0] * E6_TO_RAD, tee[1] * E6_TO_RAD] as Array<Double>);
        var m = map.toLocal([mid[0] * E6_TO_RAD, mid[1] * E6_TO_RAD] as Array<Double>);
        var g = map.toScreen(map.mid[0], map.mid[1]);
        var ts = map.toScreen(0.0, 0.0);
        if ($.localDistance(t, [0.0, 0.0]) > 2 || $.localDistance(m, map.mid) > 2) {
            logger.error("size " + sz + ": local frame mismatch");
            return false;
        }
        // Green must sit above tee, within screen bounds, vertically aligned.
        if (g[1] >= ts[1] - 50 || g[1] < 10 || ts[1] > sz - 10 || g[0] != ts[0]) {
            logger.error("size " + sz + ": green " + g + " tee " + ts);
            return false;
        }
        var zmap = new $.HoleMap(course.id, 0, mapData, true, sz, sz);
        if (!zmap.hasZoom || !zmap.zoomed || zmap.startS < 200.0) {
            logger.error("size " + sz + ": zoom view failed");
            return false;
        }
    }
    return true;
}

//! A position `north` metres north of a microdegree point, in radians.
function testPos(e6 as Array<Number>, north as Float) as Array<Double> {
    return [e6[0] * E6_TO_RAD + north / EARTH_RADIUS_M, e6[1] * E6_TO_RAD] as Array<Double>;
}

(:test)
function testAutoStrokes(logger as Logger) as Boolean {
    return $.autoStrokes(5, 0) == 5 && $.autoStrokes(5, 1) == 6
        && $.autoStrokes(0, 0) == 1 && $.autoStrokes(14, 3) == 15;
}

(:test)
function testCourseStoreAndEviction(logger as Logger) as Boolean {
    CourseStore.clearAll();
    for (var i = 0; i < MAX_CACHED_COURSES + 2; i++) {
        var cid = "way/" + (1000 + i);
        var data = $.makeTestCourseData(cid, "Course " + i);
        var entry = CourseStore.saveCourse(data, true, "way/1000");
        CourseStore.saveHoleMap(entry["slot"] as Number, 0, $.makeTestHoleMapData());
    }
    var list = CourseStore.listCourses();
    if (list.size() != MAX_CACHED_COURSES) {
        logger.error("expected " + MAX_CACHED_COURSES + " cached, got " + list.size());
        CourseStore.clearAll();
        return false;
    }
    // Protected course way/1000 must survive LRU eviction.
    var protectedCourse = CourseStore.loadCourse("way/1000");
    var newest = CourseStore.loadCourse("way/" + (1000 + MAX_CACHED_COURSES + 1));
    var mapOk = newest != null && CourseStore.loadHoleMapData(newest.slot, 0) != null;
    CourseStore.clearAll();
    return protectedCourse != null && newest != null && mapOk;
}

(:test)
function testOverpassParserNearbyAndCourse(logger as Logger) as Boolean {
    var nearbyPayload = {
        "elements" => [
            {
                "type" => "relation", "id" => 200,
                "bounds" => {"minlat" => -35.25, "minlon" => 149.02, "maxlat" => -35.24, "maxlon" => 149.03},
                "tags" => {"leisure" => "golf_course", "name" => "Far Course"}
            },
            {
                "type" => "way", "id" => 100,
                "bounds" => {"minlat" => -35.229, "minlon" => 148.997, "maxlat" => -35.217, "maxlon" => 149.007},
                "tags" => {"leisure" => "golf_course", "name" => "Near Course"}
            }
        ]
    } as Dictionary;
    var items = OverpassParser.parseNearby(nearbyPayload, -35.223d, 149.002d);
    if (items.size() != 2 || !"way/100".equals(items[0]["id"] as Object?)) {
        logger.error("nearby sort failed: " + items);
        return false;
    }

    // Hole 1 drawn backwards (green -> tee) must be flipped automatically.
    var coursePayload = {
        "elements" => [
            {
                "type" => "way", "id" => 1,
                "tags" => {"golf" => "hole", "ref" => "1", "par" => "4"},
                "geometry" => [
                    {"lat" => -35.2200d, "lon" => 149.0000d},
                    {"lat" => -35.2230d, "lon" => 149.0000d}
                ]
            },
            {
                "type" => "way", "id" => 2,
                "tags" => {"golf" => "green"},
                "bounds" => {"minlat" => -35.22015d, "minlon" => 148.99985d, "maxlat" => -35.21985d, "maxlon" => 149.00015d}
            }
        ]
    } as Dictionary;
    var parsed = OverpassParser.parseCourse("way/100", "Near Course", coursePayload);
    if (parsed == null) {
        logger.error("parseCourse returned null");
        return false;
    }
    var c = new $.Course(parsed, -1);
    var tee = c.point(0, "tee") as Array<Number>;
    var pos = [tee[0] * E6_TO_RAD, tee[1] * E6_TO_RAD] as Array<Double>;
    var f = $.distanceTo(pos, c.point(0, "f")) as Number;
    var m = $.distanceTo(pos, c.point(0, "m")) as Number;
    var b = $.distanceTo(pos, c.point(0, "b")) as Number;
    logger.debug("overpass hole 1 flipped F/M/B: " + f + "/" + m + "/" + b);
    return c.count() == 1 && c.par(0) == 4 && f < m && m < b && m > 300;
}

(:test)
function testNominatimParser(logger as Logger) as Boolean {
    var payload = {
        "features" => [
            {
                "bbox" => [-121.95d, 36.557d, -121.928d, 36.571d],
                "properties" => {
                    "osm_type" => "relation",
                    "osm_id" => 3741806,
                    "category" => "leisure",
                    "type" => "golf_course",
                    "name" => "Pebble Beach Golf Links",
                    "display_name" => "Pebble Beach Golf Links, California, USA"
                }
            },
            {
                "bbox" => [-121.95d, 36.56d, -121.94d, 36.57d],
                "properties" => {
                    "osm_type" => "way",
                    "osm_id" => 999,
                    "category" => "amenity",
                    "type" => "restaurant",
                    "name" => "Clubhouse Grill",
                    "display_name" => "Clubhouse Grill, California"
                }
            }
        ]
    } as Dictionary;
    var res = OverpassParser.parseNominatim(payload);
    // Should prefer leisure=golf_course over the restaurant POI.
    return res.size() == 1 && "relation/3741806".equals(res[0]["id"] as Object?);
}

(:test)
function testCourseSwitchingAndStrokeCounting(logger as Logger) as Boolean {
    Storage.deleteValue("scores");
    Storage.deleteValue("counts");
    Storage.deleteValue("courseId");
    var c1 = new $.Course($.makeTestCourseData("way/1", "Course One"), -1);
    var c2 = new $.Course($.makeTestCourseData("way/2", "Course Two"), -1);
    var round = new $.Round(c1);
    if (!round.isEmpty()) {
        logger.error("new round should be empty");
        round.finish(false);
        return false;
    }
    round.switchCourse(c2);
    var switched = "way/2".equals(round.course.id) && round.hole == 0;

    // Count 4 strokes, undo 1 -> 3 counted; survives restart.
    var green = round.course.point(0, "m") as Array<Number>;
    round.pos = $.testPos(green, -150.0);
    round.addStroke();
    round.addStroke();
    round.addStroke();
    round.addStroke();
    round.removeStroke();
    var countedOk = round.countOn(0) == 3 && !round.isEmpty();

    round.discardRecording();
    var again = new $.Round(c2);
    var kept = again.countOn(0) == 3 && again.hole == 0;
    again.finish(false);

    // Walking onto another hole's tee and counting a stroke must NOT auto-jump holes.
    round = new $.Round(c2);
    round.pos = $.testPos(green, 0.0);
    round.addStroke();
    var tee2 = round.course.point(1, "tee") as Array<Number>;
    round.pos = [tee2[0] * E6_TO_RAD, tee2[1] * E6_TO_RAD] as Array<Double>;
    round.addStroke();
    var stayed = round.hole == 0 && round.countOn(0) == 2 && round.countOn(1) == 0;
    round.finish(false);

    return switched && countedOk && kept && stayed;
}

(:test)
function testTeeStripAndMissingPoints(logger as Logger) as Boolean {
    var course = new $.Course($.makeTestCourseData("way/1", "Strip Test"), -1);
    var tee = course.point(0, "tee") as Array<Number>;
    var tee2 = course.point(0, "tee2") as Array<Number>;
    var f = 0.5;
    var onStrip = [(tee[0] + (tee2[0] - tee[0]) * f) * E6_TO_RAD, (tee[1] + (tee2[1] - tee[1]) * f) * E6_TO_RAD] as Array<Double>;
    var strip = course.teeStripDistance(onStrip, 0) as Number;
    var point = $.distanceTo(onStrip, tee) as Number;

    // Defensive check: missing tee or green must return null rather than crashing.
    var sparse = new $.Course({"id" => "s", "name" => "Sparse", "holes" => [{"n" => 1, "par" => 4}]} as Dictionary, -1);
    var nullTee = sparse.teeStripDistance(onStrip, 0) == null;
    var nullMid = sparse.point(0, "m") == null;
    return strip <= 2 && point > 30 && nullTee && nullMid;
}

(:test)
function testPuttsRaiseScore(logger as Logger) as Boolean {
    Storage.deleteValue("scores");
    Storage.deleteValue("counts");
    Storage.deleteValue("courseId");
    var round = new $.Round(new $.Course($.makeTestCourseData("way/1", "Score Test"), -1));
    round.addStroke();
    round.addStroke();
    round.addStroke();
    var view = new $.ScoreView(round, 0);
    var start = view.values[SC_STROKES] == 3 && view.values[SC_PUTTS] == 2;
    view.next();
    view.adjust(1);
    view.adjust(1);
    view.adjust(1);
    var raised = view.values[SC_PUTTS] == 5 && view.values[SC_STROKES] == 6;
    view.prev();
    view.adjust(-1);
    view.adjust(-1);
    var lowered = view.values[SC_STROKES] == 4 && view.values[SC_PUTTS] == 3;
    round.finish(false);
    return start && raised && lowered;
}

(:test)
function testLastShotDistanceAndTapProjection(logger as Logger) as Boolean {
    Storage.deleteValue("scores");
    Storage.deleteValue("counts");
    Storage.deleteValue("courseId");
    var course = new $.Course($.makeTestCourseData("way/9", "Shot Test"), -1);
    var round = new $.Round(course);
    var tee = course.point(0, "tee") as Array<Number>;
    round.pos = $.testPos(tee, 0.0);
    round.addStroke();
    round.pos = $.testPos(tee, 185.0);
    var shotM = round.lastShotDistanceM();
    var shotOk = shotM != null && shotM >= 183 && shotM <= 187;
    round.setHole(1);
    var clearedOnHole = round.lastShotDistanceM() == null;
    round.finish(false);

    // Touch tap screen -> local metres inverse round-trip on AMOLED (454px) and MIP (260px).
    var mapData = $.makeTestHoleMapData();
    var m454 = new $.HoleMap(course.id, 0, mapData, false, 454, 454);
    var pt = [18.0f, 240.0f] as Array<Float>;
    var scr = m454.toScreen(pt[0], pt[1]);
    var back = m454.fromScreen(scr[0], scr[1]);
    var tapOk = $.localDistance(pt, back) <= 3;

    return shotOk && clearedOnHole && tapOk;
}

(:test)
function testUsageCountOncePerDay(logger as Logger) as Boolean {
    var savedId = Storage.getValue(UsageCount.ID_KEY);
    var savedDay = Storage.getValue(UsageCount.DAY_KEY);
    Storage.deleteValue(UsageCount.ID_KEY);
    Storage.deleteValue(UsageCount.DAY_KEY);
    UsageCount._lastTryMs = null;

    // 16 hex characters, kept once made, and a fresh one differs.
    var id = UsageCount.userId();
    var chars = id.toCharArray();
    var good = chars.size() == 16;
    for (var i = 0; i < chars.size(); i++) {
        good = good && "0123456789abcdef".find(chars[i].toString()) != null;
    }
    good = good && UsageCount.userId().equals(id);
    Storage.deleteValue(UsageCount.ID_KEY);
    good = good && !UsageCount.userId().equals(id);

    // Only when switched on, with a phone, and not yet counted today.
    var due = UsageCount.isDue(true, true, 100, 5000) && !UsageCount.isDue(false, true, 100, 5000)
        && !UsageCount.isDue(true, false, 100, 5000);
    // A failed try waits a minute, then goes again.
    UsageCount._lastTryMs = 5000;
    var retry = !UsageCount.isDue(true, true, 100, 64999) && UsageCount.isDue(true, true, 100, 65000);
    // Only a 200 from the server counts as sent.
    var ping = new $.UsagePing(100);
    ping.onReply(503, null);
    ping.onReply(-104, null);
    retry = retry && UsageCount.isDue(true, true, 100, 65000);
    ping.onReply(200, null);
    var daily = !UsageCount.isDue(true, true, 100, 65000) && UsageCount.isDue(true, true, 101, 65000);

    // These four values and nothing else, and this test build itself sends nothing.
    var p = UsageCount.params();
    var fields = p.size() == 4 && p.hasKey("app") && p.hasKey("id") && p.hasKey("v") && p.hasKey("m");
    var quiet = !$.COUNT_USERS;

    UsageCount._lastTryMs = null;
    restoreStorage(UsageCount.ID_KEY, savedId);
    restoreStorage(UsageCount.DAY_KEY, savedDay);
    logger.debug("" + [good, due, retry, daily, fields, quiet]);
    return good && due && retry && daily && fields && quiet;
}

(:debug)
function restoreStorage(key as String, value as Storage.ValueType?) as Void {
    if (value == null) {
        Storage.deleteValue(key);
    } else {
        Storage.setValue(key, value);
    }
}
