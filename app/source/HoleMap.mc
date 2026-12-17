import Toybox.Graphics;
import Toybox.Lang;
import Toybox.Math;

//! Shape codes from extract_course.py / Course API, in draw order.
enum {
    MAP_ROUGH,
    MAP_FAIRWAY,
    MAP_WATER,
    MAP_BUNKER,
    MAP_GREEN,
    MAP_TEE
}

const MAP_CANONICAL_PX = 260.0f;
const MAP_CANONICAL_HALF = 130.0f;

//! One view of a hole's diagram; see hole_maps() in extract_course.py. Each hole
//! has a whole-hole view and, if it's long enough, an approach close-up. Shapes
//! arrive in canonical 260x260 coordinates and are scaled dynamically to fit any
//! round Garmin display (218px to 454px).
class HoleMap {

    public var hole as Number;
    public var courseId as String;
    public var zoomed as Boolean;
    public var hasZoom as Boolean;
    //! How far along the hole line this view starts (0 for the whole hole).
    public var startS as Float;
    public var kinds as Array<Number> = [];
    public var polys as Array<Array<Graphics.Point2D>> = [];
    public var mid as Array<Float>;
    //! Screen positions [leftX, leftY, rightX, rightY] for the distance labels, clear of the drawing.
    public var labels as Array<Number>;
    public var length as Float = 0.0;

    private var _line as Array<Number>;
    private var _oLat as Double;
    private var _oLon as Double;
    private var _cosLat as Double;
    private var _ux as Float;
    private var _uy as Float;
    private var _kx as Float;
    private var _ky as Float;
    private var _cx as Float;
    private var _cy as Float;
    private var _sx as Number;
    private var _sy as Number;

    public function initialize(onCourseId as String, i as Number, data as Dictionary, wantZoom as Boolean, width as Number, height as Number) {
        hole = i;
        courseId = onCourseId;
        var views = data["views"] as Array<Dictionary>;
        hasZoom = views.size() > 1;
        zoomed = wantZoom && hasZoom;
        var view = views[zoomed ? 1 : 0];
        var o = data["o"] as Array<Number>;
        var u = data["u"] as Array<Number>;
        var m = data["m"] as Array<Number>;
        var k = view["k"] as Array<Number>;
        var c = view["c"] as Array<Number>;
        var rawLab = view["lab"] as Array<Number>;

        var minDim = width < height ? width : height;
        var scale = minDim.toFloat() / MAP_CANONICAL_PX;
        _sx = width / 2;
        _sy = height / 2;

        startS = (view["s0"] as Number).toFloat();
        labels = [
            scaleX(rawLab[0], scale),
            scaleY(rawLab[1], scale),
            scaleX(rawLab[2], scale),
            scaleY(rawLab[3], scale)
        ];
        _oLat = o[0] * E6_TO_RAD;
        _oLon = o[1] * E6_TO_RAD;
        _cosLat = Math.cos(_oLat).toDouble();
        _ux = u[0] / 10000.0;
        _uy = u[1] / 10000.0;
        _kx = (k[0] / 1000.0) * scale;
        _ky = (k[1] / 1000.0) * scale;
        _cx = c[0].toFloat();
        _cy = c[1].toFloat();
        mid = [m[0].toFloat(), m[1].toFloat()];

        _line = data["line"] as Array<Number>;
        for (var j = 2; j < _line.size(); j += 2) {
            length += segment(j);
        }

        var shapes = view["shapes"] as Array<Array<Number>>;
        kinds = new [shapes.size()] as Array<Number>;
        polys = new [shapes.size()] as Array<Array<Graphics.Point2D>>;
        for (var s = 0; s < shapes.size(); s++) {
            var flat = shapes[s];
            kinds[s] = flat[0];
            var pts = new [(flat.size() - 1) / 2] as Array<Graphics.Point2D>;
            for (var p = 0; p < pts.size(); p++) {
                pts[p] = [scaleX(flat[1 + 2 * p], scale), scaleY(flat[2 + 2 * p], scale)];
            }
            polys[s] = pts;
        }
    }

    private function scaleX(px as Number, scale as Float) as Number {
        return Math.round(_sx + (px - MAP_CANONICAL_HALF) * scale).toNumber();
    }

    private function scaleY(py as Number, scale as Float) as Number {
        return Math.round(_sy + (py - MAP_CANONICAL_HALF) * scale).toNumber();
    }

    public function toScreen(x as Float, y as Float) as [Number, Number] {
        return [Math.round(_sx + (x - _cx) * _kx).toNumber(), Math.round(_sy - (y - _cy) * _ky).toNumber()];
    }

    //! Inverse of toScreen: screen pixel (px, py) to local metres [x, y].
    public function fromScreen(px as Number, py as Number) as Array<Float> {
        var lx = _kx != 0.0f ? (_cx + (px - _sx).toFloat() / _kx) : _cx;
        var ly = _ky != 0.0f ? (_cy - (py - _sy).toFloat() / _ky) : _cy;
        return [lx, ly] as Array<Float>;
    }

    //! GPS position in radians to local metres.
    public function toLocal(pos as Array<Double>) as Array<Float> {
        var east = (pos[1] - _oLon) * _cosLat * EARTH_RADIUS_M;
        var north = (pos[0] - _oLat) * EARTH_RADIUS_M;
        return [(east * _uy - north * _ux).toFloat(), (east * _ux + north * _uy).toFloat()];
    }

    //! Point at distance s along the hole line (tee to green), clamped to its ends.
    public function pointAlong(s as Float) as Array<Float> {
        var left = s < 0 ? 0.0 : s;
        for (var j = 2; j < _line.size(); j += 2) {
            var len = segment(j);
            if (left <= len || j + 2 >= _line.size()) {
                var t = len > 0 ? (left > len ? 1.0 : left / len) : 0.0;
                return [
                    _line[j - 2] + (_line[j] - _line[j - 2]) * t,
                    _line[j - 1] + (_line[j + 1] - _line[j - 1]) * t
                ] as Array<Float>;
            }
            left -= len;
        }
        return [_line[0].toFloat(), _line[1].toFloat()];
    }

    private function segment(j as Number) as Float {
        var dx = _line[j] - _line[j - 2];
        var dy = _line[j + 1] - _line[j - 1];
        return Math.sqrt(dx * dx + dy * dy).toFloat();
    }
}

function localDistance(a as Array<Float>, b as Array<Float>) as Number {
    var dx = a[0] - b[0];
    var dy = a[1] - b[1];
    return Math.round(Math.sqrt(dx * dx + dy * dy)).toNumber();
}
