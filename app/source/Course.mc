import Toybox.Lang;
import Toybox.Math;

//! Microdegrees to radians.
const E6_TO_RAD = 1.7453292519943295e-8d;
const EARTH_RADIUS_M = 6371008.8d;

//! Course data loaded from CourseStore or created directly in tests.
//! Points are [lat, lon] in integer microdegrees; each hole has tee, f(ront),
//! m(iddle), b(ack) (any of which may be null on partially mapped courses).
class Course {

    public var id as String;
    public var name as String;
    public var src as String;
    public var hasMaps as Boolean;
    //! Storage slot in CourseStore, or -1 for an in-memory course.
    public var slot as Number;
    private var _holes as Array<Dictionary>;

    public function initialize(data as Dictionary, storageSlot as Number) {
        var rawId = data["id"];
        id = rawId instanceof String ? rawId : "unknown";
        var rawName = data["name"];
        name = rawName instanceof String && rawName.length() > 0 ? rawName : "Golf Course";
        var rawSrc = data["src"];
        src = rawSrc instanceof String ? rawSrc : "OpenStreetMap contributors (ODbL)";
        var rawMaps = data["hasMaps"];
        hasMaps = rawMaps instanceof Boolean ? rawMaps : false;
        slot = storageSlot;
        var h = data["holes"];
        _holes = h instanceof Array ? (h as Array<Dictionary>) : ([] as Array<Dictionary>);
    }

    //! Short name suitable for menus and toasts.
    public function label() as String {
        if (name.length() <= 22) {
            return name;
        }
        return (name.substring(0, 21) as String) + ".";
    }

    public function count() as Number {
        return _holes.size();
    }

    //! Displayed hole number (1-based), honoring custom numbering on 9-hole / split courses.
    public function holeNumber(i as Number) as Number {
        if (i < 0 || i >= _holes.size()) {
            return i + 1;
        }
        var n = _holes[i]["n"];
        return n instanceof Number && n > 0 ? n : (i + 1);
    }

    public function par(i as Number) as Number {
        if (i < 0 || i >= _holes.size()) {
            return 4;
        }
        var p = _holes[i]["par"];
        return p instanceof Number && p >= 2 && p <= 7 ? p : 4;
    }

    //! A point on hole i: "tee", "tee2", "f", "m" or "b". Null when the course lacks it.
    public function point(i as Number, key as String) as Array<Number>? {
        if (i < 0 || i >= _holes.size()) {
            return null;
        }
        var pt = _holes[i][key];
        if (pt instanceof Array && pt.size() >= 2 && pt[0] instanceof Number && pt[1] instanceof Number) {
            return pt as Array<Number>;
        }
        return null;
    }

    //! Hole length in metres along the mapped hole line (usually from the back tee).
    public function length(i as Number) as Number {
        if (i < 0 || i >= _holes.size()) {
            return 0;
        }
        var l = _holes[i]["len"];
        return l instanceof Number && l > 0 ? l : 0;
    }

    //! Metres from a position (radians) to hole i's teeing strip: the start of the
    //! hole line from the back tee to "tee2", where the forward tees are.
    //! Returns null if the hole has no mapped tee.
    public function teeStripDistance(pos as Array<Double>, i as Number) as Number? {
        var a = point(i, "tee");
        if (a == null) {
            return null;
        }
        var b = point(i, "tee2");
        if (b == null) {
            return $.distanceTo(pos, a);
        }
        // Flat metres around the back tee are plenty accurate over 100 m.
        var k = Math.cos(a[0] * E6_TO_RAD);
        var px = (pos[1] - a[1] * E6_TO_RAD) * k * EARTH_RADIUS_M;
        var py = (pos[0] - a[0] * E6_TO_RAD) * EARTH_RADIUS_M;
        var bx = (b[1] - a[1]) * E6_TO_RAD * k * EARTH_RADIUS_M;
        var by = (b[0] - a[0]) * E6_TO_RAD * EARTH_RADIUS_M;
        var l2 = bx * bx + by * by;
        var t = l2 > 0 ? (px * bx + py * by) / l2 : 0.0;
        t = t < 0 ? 0.0 : (t > 1 ? 1.0 : t);
        var dx = px - t * bx;
        var dy = py - t * by;
        return Math.round(Math.sqrt(dx * dx + dy * dy)).toNumber();
    }

    public function pars() as Array<Number> {
        var out = new [_holes.size()] as Array<Number>;
        for (var i = 0; i < _holes.size(); i++) {
            out[i] = par(i);
        }
        return out;
    }
}

//! Great-circle distance in whole metres from a position in radians to a
//! point in microdegrees, or null if either is missing.
function distanceTo(pos as Array<Double>?, e6 as Array<Number>?) as Number? {
    if (pos == null || e6 == null) {
        return null;
    }
    var lat1 = pos[0];
    var lat2 = e6[0] * E6_TO_RAD;
    var dLat = lat2 - lat1;
    var dLon = e6[1] * E6_TO_RAD - pos[1];
    var s1 = Math.sin(dLat / 2);
    var s2 = Math.sin(dLon / 2);
    var a = s1 * s1 + Math.cos(lat1) * Math.cos(lat2) * s2 * s2;
    if (a < 0.0d) {
        a = 0.0d;
    } else if (a > 1.0d) {
        a = 1.0d;
    }
    return Math.round(2 * EARTH_RADIUS_M * Math.asin(Math.sqrt(a))).toNumber();
}

//! Great-circle distance in whole metres between two positions in radians.
function distanceBetweenRad(a as Array<Double>?, b as Array<Double>?) as Number? {
    if (a == null || b == null) {
        return null;
    }
    var lat1 = a[0];
    var lat2 = b[0];
    var dLat = lat2 - lat1;
    var dLon = b[1] - a[1];
    var s1 = Math.sin(dLat / 2);
    var s2 = Math.sin(dLon / 2);
    var h = s1 * s1 + Math.cos(lat1) * Math.cos(lat2) * s2 * s2;
    if (h < 0.0d) {
        h = 0.0d;
    } else if (h > 1.0d) {
        h = 1.0d;
    }
    return Math.round(2 * EARTH_RADIUS_M * Math.asin(Math.sqrt(h))).toNumber();
}
