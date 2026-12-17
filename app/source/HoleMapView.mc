import Toybox.Graphics;
import Toybox.Lang;
import Toybox.Math;
import Toybox.WatchUi;

//! Hole diagram with your position. START toggles a target marker that
//! UP/DOWN move along the hole, showing you -> target and target -> green.
//! When a course was downloaded without polygon maps (direct OSM mode), renders
//! a clean tee-to-green GPS schematic instead.
class HoleMapView extends WatchUi.View {

    //! Rough, fairway, water, bunker, green, tee (MAP_* order).
    private const COLORS = [0x005500, 0x00AA00, 0x0055FF, 0xFFFFAA, 0x55FF55, 0xAAAAAA];
    private const TARGET_STEP_M = 10.0;
    //! Switch to the approach close-up inside ZOOM_IN_M of the green, back out beyond ZOOM_OUT_M.
    private const ZOOM_IN_M = 200;
    private const ZOOM_OUT_M = 230;
    private const TARGET_AHEAD_MAX_M = 150.0;

    public var targetS as Float?;
    public var targetPt as Array<Float>?;
    private var _round as Round;
    private var _map as HoleMap?;
    private var _loadedHole as Number = -1;
    private var _loadedCourseId as String = "";
    private var _loadedHasMaps as Boolean = false;

    public function initialize(round as Round) {
        View.initialize();
        _round = round;
    }

    public function onShow() as Void {
        mainScreenShown = true;
    }

    public function onHide() as Void {
        mainScreenShown = false;
    }

    public function hasTarget() as Boolean {
        return targetS != null || targetPt != null;
    }

    public function clearTarget() as Void {
        targetS = null;
        targetPt = null;
        WatchUi.requestUpdate();
    }

    public function toggleTarget() as Void {
        var map = _map;
        if (hasTarget() || map == null) {
            targetS = null;
            targetPt = null;
        } else {
            // Start halfway between you and the green, at most 150 m ahead.
            var pos = _round.pos;
            var from = pos != null ? clampS(map.toLocal(pos)[1], map) : 0.0;
            var ahead = (map.length - from) / 2;
            targetS = from + (ahead > TARGET_AHEAD_MAX_M ? TARGET_AHEAD_MAX_M : ahead);
            targetPt = null;
        }
        WatchUi.requestUpdate();
    }

    //! Touchscreen tap: drop the yellow target pin anywhere on the hole map
    //! (bunker lip, water carry, layup zone), or tap near the current pin to clear it.
    public function setTargetAtScreen(px as Number, py as Number) as Void {
        var map = _map;
        if (map == null) {
            return;
        }
        var cur = currentTarget(map);
        if (cur != null) {
            var curPx = map.toScreen(cur[0], cur[1]);
            var dx = px - curPx[0];
            var dy = py - curPx[1];
            if (dx * dx + dy * dy <= 484) {
                clearTarget();
                return;
            }
        }
        targetPt = map.fromScreen(px, py);
        targetS = null;
        WatchUi.requestUpdate();
    }

    //! +1 moves the target towards the green, -1 back towards the tee.
    public function moveTarget(dir as Number) as Void {
        var map = _map;
        if (map == null) {
            return;
        }
        var s = targetS;
        if (s != null) {
            targetS = clampS(s + dir * TARGET_STEP_M, map);
            WatchUi.requestUpdate();
        } else if (targetPt != null) {
            var baseS = clampS(targetPt[1], map);
            targetS = clampS(baseS + dir * TARGET_STEP_M, map);
            targetPt = null;
            WatchUi.requestUpdate();
        }
    }

    private function currentTarget(map as HoleMap) as Array<Float>? {
        if (targetPt != null) {
            return targetPt;
        }
        if (targetS != null) {
            return map.pointAlong(targetS);
        }
        return null;
    }

    public function onUpdate(dc as Dc) as Void {
        var r = _round;
        var w = dc.getWidth();
        var h = dc.getHeight();
        var cx = w / 2;
        var cy = h / 2;

        if (_loadedHole != r.hole || !_loadedCourseId.equals(r.course.id) || _loadedHasMaps != r.course.hasMaps) {
            _map = null;
            _loadedHole = r.hole;
            _loadedCourseId = r.course.id;
            _loadedHasMaps = r.course.hasMaps;
            targetS = null;
            targetPt = null;
            var raw = CourseStore.loadHoleMapData(r.course.slot, r.hole);
            if (raw != null) {
                _map = new $.HoleMap(r.course.id, r.hole, raw, false, w, h);
            }
        }

        var map = _map;
        if (map == null) {
            drawSchematic(dc, r, w, h);
            return;
        }

        var pos0 = r.pos;
        if (map.hasZoom && pos0 != null) {
            var toGreen = $.localDistance(map.toLocal(pos0), map.mid);
            var wantZoom = map.zoomed ? toGreen <= ZOOM_OUT_M : toGreen <= ZOOM_IN_M;
            if (wantZoom != map.zoomed) {
                var raw2 = CourseStore.loadHoleMapData(r.course.slot, r.hole);
                if (raw2 != null) {
                    _map = null;
                    map = new $.HoleMap(r.course.id, r.hole, raw2, wantZoom, w, h);
                    _map = map;
                    var t0 = targetS;
                    if (t0 != null) {
                        targetS = clampS(t0, map);
                    }
                }
            }
        }

        dc.setColor(Graphics.COLOR_BLACK, Graphics.COLOR_BLACK);
        dc.clear();
        for (var s = 0; s < map.polys.size(); s++) {
            dc.setColor(COLORS[map.kinds[s]], Graphics.COLOR_TRANSPARENT);
            dc.fillPolygon(map.polys[s]);
        }

        var pos = r.pos;
        var you = pos != null ? map.toLocal(pos) : null;
        var green = map.mid;
        var holeNum = r.course.holeNumber(r.hole);

        var target = currentTarget(map);
        if (target != null) {
            var t = map.toScreen(target[0], target[1]);
            var g = map.toScreen(green[0], green[1]);
            dc.setPenWidth(2);
            dc.setColor(Graphics.COLOR_YELLOW, Graphics.COLOR_TRANSPARENT);
            dc.drawLine(t[0], t[1], g[0], g[1]);
            if (you != null) {
                var p = map.toScreen(you[0], you[1]);
                dc.drawLine(p[0], p[1], t[0], t[1]);
            }
            dc.setPenWidth(1);
            var ringR = (w * 0.03f).toNumber() + 1;
            var dotR = (w * 0.012f).toNumber() + 1;
            dc.drawCircle(t[0], t[1], ringR);
            dc.fillCircle(t[0], t[1], dotR);

            var toTarget = you != null ? $.toDisplayDist($.localDistance(you, target)) : null;
            var toGreen = $.toDisplayDist($.localDistance(target, green));
            label(dc, map.labels[0], map.labels[1], "TARGET", toTarget, null, Graphics.COLOR_GREEN);
            label(dc, map.labels[2], map.labels[3], "GREEN", toGreen, null, Graphics.COLOR_GREEN);
        } else {
            var toMid = you != null ? $.toDisplayDist($.localDistance(you, green)) : null;
            var lenVal = $.toDisplayDist(r.course.length(r.hole));
            label(dc, map.labels[0], map.labels[1], "HOLE " + holeNum, lenVal,
                "PAR " + r.course.par(r.hole), Graphics.COLOR_LT_GRAY);
            label(dc, map.labels[2], map.labels[3], "MID", toMid, $.unitShort(), Graphics.COLOR_GREEN);
        }

        if (you != null) {
            drawYou(dc, map.toScreen(you[0], you[1]), cx, cy, w);
        }
    }

    //! Clean tee-to-green schematic when detailed polygon maps aren't cached.
    private function drawSchematic(dc as Dc, r as Round, w as Number, h as Number) as Void {
        var cx = w / 2;
        var cy = h / 2;
        var teeY = (h * 0.78f).toNumber();
        var greenY = (h * 0.22f).toNumber();
        var greenR = (w * 0.06f).toNumber();
        var teeW = (w * 0.07f).toNumber();
        var teeH = (h * 0.025f).toNumber();

        dc.setColor(Graphics.COLOR_BLACK, Graphics.COLOR_BLACK);
        dc.clear();

        // Fairway corridor
        var fwHalf = (w * 0.06f).toNumber();
        dc.setColor(0x005500, Graphics.COLOR_TRANSPARENT);
        dc.fillRoundedRectangle(cx - fwHalf, greenY, fwHalf * 2, teeY - greenY, fwHalf);

        // Centre line
        dc.setColor(0x00AA00, Graphics.COLOR_TRANSPARENT);
        dc.setPenWidth(2);
        dc.drawLine(cx, teeY, cx, greenY);
        dc.setPenWidth(1);

        // Tee box and green
        dc.setColor(0xAAAAAA, Graphics.COLOR_TRANSPARENT);
        dc.fillRectangle(cx - teeW / 2, teeY - teeH / 2, teeW, teeH);
        dc.setColor(0x55FF55, Graphics.COLOR_TRANSPARENT);
        dc.fillCircle(cx, greenY, greenR);

        // Player dot along tee -> green axis if GPS available.
        var pos = r.pos;
        var midPt = r.course.point(r.hole, "m");
        var teePt = r.course.point(r.hole, "tee");
        var toMidM = $.distanceTo(pos, midPt);
        var holeLenM = r.course.length(r.hole);
        if (holeLenM <= 0 && teePt != null && midPt != null) {
            var teeRad = [teePt[0] * E6_TO_RAD, teePt[1] * E6_TO_RAD] as Array<Double>;
            var d = $.distanceTo(teeRad, midPt);
            if (d != null) {
                holeLenM = d;
            }
        }
        if (toMidM != null && holeLenM > 0) {
            var frac = 1.0f - (toMidM.toFloat() / holeLenM.toFloat());
            frac = frac < 0.0f ? 0.0f : (frac > 1.0f ? 1.0f : frac);
            var py = teeY - Math.round(frac * (teeY - greenY)).toNumber();
            drawYou(dc, [cx, py], cx, cy, w);
        }

        var holeNum = r.course.holeNumber(r.hole);
        var lenVal = holeLenM > 0 ? $.toDisplayDist(holeLenM) : null;
        label(dc, (w * 0.22f).toNumber(), cy, "HOLE " + holeNum, lenVal,
            "PAR " + r.course.par(r.hole), Graphics.COLOR_LT_GRAY);
        label(dc, (w * 0.78f).toNumber(), cy, "MID", $.toDisplayDist(toMidM),
            $.unitShort(), Graphics.COLOR_GREEN);

        dc.setColor(Graphics.COLOR_DK_GRAY, Graphics.COLOR_TRANSPARENT);
        dc.drawText(cx, (h * 0.90f).toNumber(), Graphics.FONT_XTINY, "GPS schematic",
            Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER);
    }

    //! Your position; a hollow ring pinned to the screen edge when off the diagram.
    private function drawYou(dc as Dc, p as [Number, Number], cx as Number, cy as Number, w as Number) as Void {
        var dx = p[0] - cx;
        var dy = p[1] - cy;
        var d = Math.sqrt(dx * dx + dy * dy);
        var edge = cx - (w * 0.045f).toNumber();
        var outerR = (w * 0.027f).toNumber();
        var innerR = (w * 0.019f).toNumber();
        if (outerR < 5) {
            outerR = 5;
        }
        if (innerR < 3) {
            innerR = 3;
        }
        if (d > edge && d > 0) {
            var x = cx + (dx * edge / d).toNumber();
            var y = cy + (dy * edge / d).toNumber();
            dc.setColor(Graphics.COLOR_WHITE, Graphics.COLOR_TRANSPARENT);
            dc.setPenWidth(2);
            dc.drawCircle(x, y, outerR - 1);
            dc.setPenWidth(1);
            return;
        }
        dc.setColor(Graphics.COLOR_BLACK, Graphics.COLOR_TRANSPARENT);
        dc.fillCircle(p[0], p[1], outerR);
        dc.setColor(Graphics.COLOR_WHITE, Graphics.COLOR_TRANSPARENT);
        dc.fillCircle(p[0], p[1], innerR);
    }

    //! Title, number and an optional third line stacked and centred on (x, y) over one
    //! black box. Lines are spaced by full font height so they never overlap.
    private function label(dc as Dc, x as Number, y as Number, title as String, value as Number?,
            sub as String?, subColor as Graphics.ColorType) as Void {
        var small = Graphics.FONT_XTINY;
        var big = Graphics.FONT_MEDIUM;
        var number = value != null ? (value > 999 ? "999+" : value.toString()) : "--";
        var smallStep = Graphics.getFontHeight(small);
        var bigStep = Graphics.getFontHeight(big);
        var height = smallStep + bigStep + (sub != null ? smallStep : 0);
        var width = dc.getTextWidthInPixels(title, small);
        var w = dc.getTextWidthInPixels(number, big);
        width = (w > width ? w : width) + 6;
        if (sub != null) {
            var sw = dc.getTextWidthInPixels(sub, small) + 6;
            if (sw > width) {
                width = sw;
            }
        }
        var top = y - height / 2;

        dc.setColor(Graphics.COLOR_BLACK, Graphics.COLOR_BLACK);
        dc.fillRectangle(x - width / 2, top, width, height);
        dc.setColor(Graphics.COLOR_LT_GRAY, Graphics.COLOR_TRANSPARENT);
        dc.drawText(x, top, small, title, Graphics.TEXT_JUSTIFY_CENTER);
        dc.setColor(Graphics.COLOR_WHITE, Graphics.COLOR_TRANSPARENT);
        dc.drawText(x, top + smallStep, big, number, Graphics.TEXT_JUSTIFY_CENTER);
        if (sub != null) {
            dc.setColor(subColor, Graphics.COLOR_TRANSPARENT);
            dc.drawText(x, top + smallStep + bigStep, small, sub, Graphics.TEXT_JUSTIFY_CENTER);
        }
    }

    //! Keep the target on the part of the hole this view shows.
    private function clampS(s as Float, map as HoleMap) as Float {
        return s < map.startS ? map.startS : (s > map.length ? map.length : s);
    }
}

//! Map screen: UP/DOWN back to distances (or move the target), START target on/off,
//! BACK clears the target or opens the round menu.
class HoleMapDelegate extends WatchUi.BehaviorDelegate {

    private var _round as Round;
    private var _view as HoleMapView;

    public function initialize(round as Round, view as HoleMapView) {
        BehaviorDelegate.initialize();
        _round = round;
        _view = view;
    }

    public function onPreviousPage() as Boolean {
        if (_view.hasTarget()) {
            _view.moveTarget(1);
        } else {
            $.showDistances(_round, WatchUi.SLIDE_DOWN);
        }
        return true;
    }

    public function onNextPage() as Boolean {
        if (_view.hasTarget()) {
            _view.moveTarget(-1);
        } else {
            $.showDistances(_round, WatchUi.SLIDE_UP);
        }
        return true;
    }

    public function onSelect() as Boolean {
        _view.toggleTarget();
        return true;
    }

    public function onTap(clickEvent as ClickEvent) as Boolean {
        var xy = clickEvent.getCoordinates();
        _view.setTargetAtScreen(xy[0], xy[1]);
        return true;
    }

    public function onBack() as Boolean {
        if (_view.hasTarget()) {
            _view.clearTarget();
        } else {
            $.showRoundMenu(_round);
        }
        return true;
    }

    public function onMenu() as Boolean {
        $.showRoundMenu(_round);
        return true;
    }
}

function showDistances(round as Round, transition as WatchUi.SlideType) as Void {
    WatchUi.switchToView(new $.DistanceView(round), new $.DistanceDelegate(round), transition);
}

function showMap(round as Round, transition as WatchUi.SlideType) as Void {
    var view = new $.HoleMapView(round);
    WatchUi.switchToView(view, new $.HoleMapDelegate(round, view), transition);
}
