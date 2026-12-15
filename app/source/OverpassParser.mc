import Toybox.Lang;
import Toybox.Math;

//! Pure parsers converting OpenStreetMap Overpass / Nominatim responses into
//! OpenGolf course search items and compact Course dictionaries.
//! Separated from Communications so every geometry rule is unit-testable.
module OverpassParser {

    const GREEN_MATCH_M = 45.0d;
    const DEG_TO_RAD = 0.017453292519943295d;
    const BBOX_PAD_DEG = 0.0012d;

    //! Parse Overpass nearby golf_course elements into sorted picker items.
    function parseNearby(data as Dictionary, userLatDeg as Double, userLonDeg as Double) as Array<Dictionary> {
        var raw = data["elements"];
        if (!(raw instanceof Array)) {
            return [] as Array<Dictionary>;
        }
        var els = raw as Array;
        var userRad = [userLatDeg * DEG_TO_RAD, userLonDeg * DEG_TO_RAD] as Array<Double>;
        var items = [] as Array<Dictionary>;
        var seen = {} as Dictionary<String, Boolean>;

        for (var i = 0; i < els.size(); i++) {
            var el = els[i];
            if (!(el instanceof Dictionary)) {
                continue;
            }
            var elDict = el as Dictionary;
            var id = makeOsmId(elDict);
            if (id == null || seen.hasKey(id)) {
                continue;
            }
            var bbox = extractBounds(elDict);
            if (bbox == null) {
                continue;
            }
            var tags = elDict["tags"];
            var name = "";
            if (tags instanceof Dictionary) {
                var n = tags["name"];
                if (n instanceof String) {
                    name = $.trimString(n);
                }
            }
            if (name.length() == 0) {
                continue;
            }
            var cLatE6 = Math.round(((bbox[0] + bbox[2]) / 2.0d) * 1000000.0d).toNumber();
            var cLonE6 = Math.round(((bbox[1] + bbox[3]) / 2.0d) * 1000000.0d).toNumber();
            var dist = $.distanceTo(userRad, [cLatE6, cLonE6]);
            seen[id] = true;
            items.add({
                "id" => id,
                "name" => name,
                "dist" => dist != null ? dist : 0,
                "bbox" => bbox,
                "source" => "overpass"
            } as Dictionary);
        }

        // Insertion sort by distance ascending.
        for (var i = 1; i < items.size(); i++) {
            var cur = items[i];
            var curD = cur["dist"] as Number;
            var j = i - 1;
            while (j >= 0 && (items[j]["dist"] as Number) > curD) {
                items[j + 1] = items[j];
                j--;
            }
            items[j + 1] = cur;
        }
        return items;
    }

    //! Parse Nominatim GeoJSON FeatureCollection into picker items.
    //! Prioritizes features tagged leisure=golf_course over generic POIs.
    function parseNominatim(data as Dictionary) as Array<Dictionary> {
        var raw = data["features"];
        if (!(raw instanceof Array)) {
            return [] as Array<Dictionary>;
        }
        var feats = raw as Array;
        var golfItems = [] as Array<Dictionary>;
        var otherItems = [] as Array<Dictionary>;
        var seen = {} as Dictionary<String, Boolean>;

        for (var i = 0; i < feats.size(); i++) {
            var f = feats[i];
            if (!(f instanceof Dictionary)) {
                continue;
            }
            var fDict = f as Dictionary;
            var props = fDict["properties"];
            var gbbox = fDict["bbox"];
            if (!(props instanceof Dictionary) || !(gbbox instanceof Array) || gbbox.size() < 4) {
                continue;
            }
            // GeoJSON bbox is [west, south, east, north] -> store as [s, w, n, e].
            var w = toDouble(gbbox[0] as Object?);
            var s = toDouble(gbbox[1] as Object?);
            var e = toDouble(gbbox[2] as Object?);
            var n = toDouble(gbbox[3] as Object?);
            if (w == null || s == null || e == null || n == null) {
                continue;
            }
            var osmType = props["osm_type"];
            var osmId = props["osm_id"];
            if (!(osmType instanceof String) || !(osmId instanceof Number || osmId instanceof Long)) {
                continue;
            }
            var id = osmType + "/" + osmId.toString();
            if (seen.hasKey(id)) {
                continue;
            }
            seen[id] = true;

            var name = props["name"];
            var display = props["display_name"];
            var title = name instanceof String && name.length() > 0 ? name : (display instanceof String ? display : "Golf Course");
            var area = "";
            if (display instanceof String) {
                var comma = display.find(",");
                if (comma != null && comma + 1 < display.length()) {
                    area = $.trimString(display.substring(comma + 1, display.length()) as String);
                    if (area.length() > 26) {
                        area = (area.substring(0, 25) as String) + ".";
                    }
                }
            }
            var item = {
                "id" => id,
                "name" => title,
                "area" => area,
                "bbox" => [s, w, n, e] as Array<Double>,
                "source" => "overpass"
            } as Dictionary;

            var typ = props["type"] as Object?;
            var cat = props["category"] as Object?;
            if ("golf_course".equals(typ) || "leisure".equals(cat)) {
                golfItems.add(item);
            } else {
                otherItems.add(item);
            }
        }
        return golfItems.size() > 0 ? golfItems : otherItems;
    }

    //! Build a compact Course dictionary (with tee, tee2, f, m, b, par, len) from a
    //! lightweight Overpass response containing golf=hole geometries and golf=green bounds.
    function parseCourse(courseId as String, courseName as String, data as Dictionary) as Dictionary? {
        var raw = data["elements"];
        if (!(raw instanceof Array)) {
            return null;
        }
        var els = raw as Array;
        var greens = [] as Array<Dictionary>;
        var holeWays = [] as Array<Dictionary>;

        for (var i = 0; i < els.size(); i++) {
            var el = els[i];
            if (!(el instanceof Dictionary)) {
                continue;
            }
            var elDict = el as Dictionary;
            var tags = elDict["tags"];
            if (!(tags instanceof Dictionary)) {
                continue;
            }
            var kind = tags["golf"] as Object?;
            if ("green".equals(kind)) {
                var gb = extractBounds(elDict);
                if (gb != null) {
                    var midLat = (gb[0] + gb[2]) / 2.0d;
                    var midLon = (gb[1] + gb[3]) / 2.0d;
                    var cosLat = Math.cos(midLat * DEG_TO_RAD);
                    var halfY = ((gb[2] - gb[0]) / 2.0d) * DEG_TO_RAD * EARTH_RADIUS_M;
                    var halfX = ((gb[3] - gb[1]) / 2.0d) * DEG_TO_RAD * cosLat * EARTH_RADIUS_M;
                    greens.add({
                        "lat" => midLat,
                        "lon" => midLon,
                        "hx" => halfX > 4.0d ? halfX : 8.0d,
                        "hy" => halfY > 4.0d ? halfY : 8.0d
                    } as Dictionary);
                }
            } else if ("hole".equals(kind)) {
                var geom = elDict["geometry"];
                if (geom instanceof Array && geom.size() >= 2) {
                    holeWays.add(elDict);
                }
            }
        }

        var byNum = {} as Dictionary<Number, Dictionary>;

        for (var i = 0; i < holeWays.size(); i++) {
            var h = holeWays[i];
            var tags = h["tags"] as Dictionary;
            var refNum = parseLeadingInt(tags["ref"] as Object?);
            if (refNum == null || refNum < 1 || refNum > MAX_STORED_HOLES) {
                continue;
            }
            var pts = extractPoints(h["geometry"] as Array);
            if (pts.size() < 2) {
                continue;
            }

            // Detect and reverse holes drawn green -> tee.
            var startG = nearestGreen(pts[0], greens);
            var endG = nearestGreen(pts[pts.size() - 1], greens);
            var match = endG;
            if (startG != null && (endG == null || (startG[0] as Double) < (endG[0] as Double))) {
                pts = reversePoints(pts);
                match = startG;
            }

            var length = polylineLength(pts);
            var parVal = parseLeadingInt(tags["par"] as Object?);
            if (parVal == null || parVal < 3 || parVal > 6) {
                parVal = inferPar(length);
            }

            var stripDist = length * 0.35d;
            if (stripDist > 100.0d) {
                stripDist = 100.0d;
            }
            var tee2Pt = pointAlongPolyline(pts, stripDist);

            var rec = {
                "n" => refNum,
                "par" => parVal,
                "len" => Math.round(length).toNumber(),
                "tee" => toE6(pts[0]),
                "tee2" => toE6(tee2Pt)
            } as Dictionary;

            if (match != null) {
                var g = match[1] as Dictionary;
                var gLat = g["lat"] as Double;
                var gLon = g["lon"] as Double;
                var gMid = [gLat, gLon] as Array<Double>;
                rec["m"] = toE6(gMid);

                // Approach direction from the penultimate vertex (or tee) to green center.
                var approach = pts[0];
                for (var k = pts.size() - 2; k >= 0; k--) {
                    if (flatDistM(pts[k], gMid) >= 25.0d) {
                        approach = pts[k];
                        break;
                    }
                }
                var fb = computeFrontBack(approach, gMid, g["hx"] as Double, g["hy"] as Double);
                rec["f"] = toE6(fb[0]);
                rec["b"] = toE6(fb[1]);
            } else {
                // Fallback: use hole line end as middle of green so distances still work.
                var lastPt = pts[pts.size() - 1];
                rec["m"] = toE6(lastPt);
                rec["f"] = toE6(lastPt);
                rec["b"] = toE6(lastPt);
            }

            // Keep the better-mapped record if duplicate hole numbers exist.
            var existing = byNum[refNum];
            if (existing == null || (match != null && !existing.hasKey("_matched"))) {
                if (match != null) {
                    rec["_matched"] = true;
                }
                byNum[refNum] = rec;
            }
        }

        // Collect sorted by hole number 1..MAX_STORED_HOLES.
        var holes = [] as Array<Dictionary>;
        for (var n = 1; n <= MAX_STORED_HOLES; n++) {
            var item = byNum[n];
            if (item != null) {
                item.remove("_matched");
                holes.add(item);
            }
        }

        // If a course has greens mapped but no numbered golf=hole ways, still fail cleanly.
        if (holes.size() == 0) {
            return null;
        }

        return {
            "id" => courseId,
            "name" => courseName,
            "src" => "OpenStreetMap contributors (ODbL)",
            "hasMaps" => false,
            "holes" => holes
        } as Dictionary;
    }

    function padBbox(bbox as Array<Double>) as Array<Double> {
        return [
            bbox[0] - BBOX_PAD_DEG,
            bbox[1] - BBOX_PAD_DEG,
            bbox[2] + BBOX_PAD_DEG,
            bbox[3] + BBOX_PAD_DEG
        ] as Array<Double>;
    }

    function makeOsmId(el as Dictionary) as String? {
        var t = el["type"];
        var i = el["id"];
        if (t instanceof String && (i instanceof Number || i instanceof Long)) {
            return t + "/" + i.toString();
        }
        return null;
    }

    function extractBounds(el as Dictionary) as Array<Double>? {
        var b = el["bounds"];
        if (!(b instanceof Dictionary)) {
            return null;
        }
        var s = toDouble(b["minlat"] as Object?);
        var w = toDouble(b["minlon"] as Object?);
        var n = toDouble(b["maxlat"] as Object?);
        var e = toDouble(b["maxlon"] as Object?);
        if (s == null || w == null || n == null || e == null) {
            return null;
        }
        return [s, w, n, e] as Array<Double>;
    }

    function extractPoints(geom as Array) as Array<Array<Double>> {
        var pts = [] as Array<Array<Double>>;
        for (var i = 0; i < geom.size(); i++) {
            var g = geom[i];
            if (g instanceof Dictionary) {
                var lat = toDouble(g["lat"] as Object?);
                var lon = toDouble(g["lon"] as Object?);
                if (lat != null && lon != null) {
                    pts.add([lat, lon] as Array<Double>);
                }
            }
        }
        return pts;
    }

    function reversePoints(pts as Array<Array<Double>>) as Array<Array<Double>> {
        var n = pts.size();
        var out = new [n] as Array<Array<Double>>;
        for (var i = 0; i < n; i++) {
            out[i] = pts[n - 1 - i];
        }
        return out;
    }

    function nearestGreen(pt as Array<Double>, greens as Array<Dictionary>) as [Double, Dictionary]? {
        var bestD = GREEN_MATCH_M + 1.0d;
        var bestG = null;
        for (var i = 0; i < greens.size(); i++) {
            var g = greens[i];
            var d = flatDistM(pt, [g["lat"] as Double, g["lon"] as Double]);
            var r = ((g["hx"] as Double) + (g["hy"] as Double)) / 2.0d;
            var edgeGap = d > r ? (d - r) : 0.0d;
            if (edgeGap <= GREEN_MATCH_M && edgeGap < bestD) {
                bestD = edgeGap;
                bestG = g;
            }
        }
        if (bestG == null) {
            return null;
        }
        return [bestD, bestG];
    }

    function computeFrontBack(approach as Array<Double>, mid as Array<Double>, hx as Double, hy as Double) as [Array<Double>, Array<Double>] {
        var cosLat = Math.cos(mid[0] * DEG_TO_RAD);
        var dx = (mid[1] - approach[1]) * DEG_TO_RAD * cosLat * EARTH_RADIUS_M;
        var dy = (mid[0] - approach[0]) * DEG_TO_RAD * EARTH_RADIUS_M;
        var len = Math.sqrt(dx * dx + dy * dy);
        if (len < 1.0d) {
            return [mid, mid];
        }
        var ux = dx / len;
        var uy = dy / len;
        // Ellipse approximation of green bounding box along approach direction.
        var rx = ux * hx;
        var ry = uy * hy;
        var reach = Math.sqrt(rx * rx + ry * ry);
        // Clamp to realistic golf green half-depth (6 m .. 24 m).
        if (reach < 6.0d) {
            reach = 6.0d;
        } else if (reach > 24.0d) {
            reach = 24.0d;
        }
        var dLat = (uy * reach) / (EARTH_RADIUS_M * DEG_TO_RAD);
        var dLon = cosLat > 0.01d ? (ux * reach) / (EARTH_RADIUS_M * cosLat * DEG_TO_RAD) : 0.0d;
        var front = [mid[0] - dLat, mid[1] - dLon] as Array<Double>;
        var back = [mid[0] + dLat, mid[1] + dLon] as Array<Double>;
        return [front, back];
    }

    function flatDistM(a as Array<Double>, b as Array<Double>) as Double {
        var cosLat = Math.cos(((a[0] + b[0]) / 2.0d) * DEG_TO_RAD);
        var dx = (b[1] - a[1]) * DEG_TO_RAD * cosLat * EARTH_RADIUS_M;
        var dy = (b[0] - a[0]) * DEG_TO_RAD * EARTH_RADIUS_M;
        return Math.sqrt(dx * dx + dy * dy).toDouble();
    }

    function polylineLength(pts as Array<Array<Double>>) as Double {
        var total = 0.0d;
        for (var i = 1; i < pts.size(); i++) {
            total += flatDistM(pts[i - 1], pts[i]);
        }
        return total;
    }

    function pointAlongPolyline(pts as Array<Array<Double>>, distM as Double) as Array<Double> {
        var left = distM;
        for (var i = 1; i < pts.size(); i++) {
            var seg = flatDistM(pts[i - 1], pts[i]);
            if (left <= seg || i == pts.size() - 1) {
                var t = seg > 0.0d ? (left > seg ? 1.0d : left / seg) : 0.0d;
                return [
                    pts[i - 1][0] + (pts[i][0] - pts[i - 1][0]) * t,
                    pts[i - 1][1] + (pts[i][1] - pts[i - 1][1]) * t
                ] as Array<Double>;
            }
            left -= seg;
        }
        return pts[0];
    }

    function inferPar(lengthM as Double) as Number {
        if (lengthM < 225.0d) {
            return 3;
        }
        if (lengthM > 430.0d) {
            return 5;
        }
        return 4;
    }

    function toE6(pt as Array<Double>) as Array<Number> {
        return [Math.round(pt[0] * 1000000.0d).toNumber(), Math.round(pt[1] * 1000000.0d).toNumber()];
    }

    function toDouble(v as Object?) as Double? {
        if (v instanceof Double) {
            return v;
        }
        if (v instanceof Float) {
            return v.toDouble();
        }
        if (v instanceof Number) {
            return v.toDouble();
        }
        if (v instanceof Long) {
            return v.toDouble();
        }
        if (v instanceof String) {
            return v.toDouble();
        }
        return null;
    }

    function parseLeadingInt(v as Object?) as Number? {
        if (v instanceof Number) {
            return v;
        }
        if (!(v instanceof String)) {
            return null;
        }
        var chars = v.toCharArray();
        var val = 0;
        var found = false;
        for (var i = 0; i < chars.size(); i++) {
            var code = chars[i].toNumber();
            if (code >= 48 && code <= 57) {
                val = val * 10 + (code - 48);
                found = true;
            } else if (found) {
                break;
            }
        }
        return found ? val : null;
    }
}
