import Toybox.Graphics;
import Toybox.Lang;
import Toybox.WatchUi;

//! Scrollable round scorecard: totals plus hole | par | score | putts | fairway | penalties.
class SummaryView extends WatchUi.View {

    private const ROWS = 5;
    private const COL_FRACS = [0.17f, 0.30f, 0.43f, 0.57f, 0.70f, 0.83f];
    private const FAIRWAYS = ["-", "H", "L", "R"];

    public var offset as Number = 0;
    private var _round as Round;

    public function initialize(round as Round) {
        View.initialize();
        _round = round;
    }

    public function scroll(delta as Number) as Void {
        var count = _round.course.count();
        var max = count > ROWS ? count - ROWS : 0;
        offset += delta;
        offset = offset < 0 ? 0 : (offset > max ? max : offset);
        WatchUi.requestUpdate();
    }

    public function onUpdate(dc as Dc) as Void {
        var r = _round;
        var count = r.course.count();
        var pars = r.course.pars();
        var t = $.totals(pars, r.scores);
        var w = dc.getWidth();
        var h = dc.getHeight();
        var cx = w / 2;
        var vc = Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER;

        dc.setColor(Graphics.COLOR_BLACK, Graphics.COLOR_BLACK);
        dc.clear();

        dc.setColor(Graphics.COLOR_WHITE, Graphics.COLOR_TRANSPARENT);
        var head = t[:thru] == 0
            ? "No holes scored"
            : t[:strokes] + " (" + $.toParString(t[:strokes] - t[:par]) + ") thru " + t[:thru];
        dc.drawText(cx, (h * 0.13f).toNumber(), Graphics.FONT_SMALL, head, vc);
        dc.setColor(Graphics.COLOR_LT_GRAY, Graphics.COLOR_TRANSPARENT);
        dc.drawText(cx, (h * 0.23f).toNumber(), Graphics.FONT_XTINY,
            "Putts " + t[:putts] + "  FIR " + t[:fwHit] + "/" + t[:fwChances] + "  GIR " + t[:gir] + "/" + t[:thru],
            vc);

        var cols = new [COL_FRACS.size()] as Array<Number>;
        for (var c = 0; c < COL_FRACS.size(); c++) {
            cols[c] = (w * COL_FRACS[c]).toNumber();
        }

        var y = (h * 0.34f).toNumber();
        var rowH = (h * 0.088f).toNumber();
        dc.setColor(Graphics.COLOR_GREEN, Graphics.COLOR_TRANSPARENT);
        var labels = ["H", "Par", "Sc", "Pt", "FW", "Pen"];
        for (var c = 0; c < cols.size(); c++) {
            dc.drawText(cols[c], y, Graphics.FONT_XTINY, labels[c], vc);
        }

        var visible = count < ROWS ? count : ROWS;
        if (offset + visible > count) {
            offset = count > visible ? count - visible : 0;
        }
        dc.setColor(Graphics.COLOR_WHITE, Graphics.COLOR_TRANSPARENT);
        for (var row = 0; row < visible; row++) {
            var i = offset + row;
            y += rowH;
            var e = r.scores[i];
            var hNum = r.course.holeNumber(i);
            var cells = e == null
                ? [hNum, pars[i], "-", "-", "-", "-"]
                : [hNum, pars[i], e[SC_STROKES], e[SC_PUTTS], FAIRWAYS[e[SC_FAIRWAY]], e[SC_PENALTIES]];
            for (var c = 0; c < cols.size(); c++) {
                dc.drawText(cols[c], y, Graphics.FONT_XTINY, cells[c].toString(), vc);
            }
        }

        var footer = r.finished ? "START courses / BACK home" : "BACK to return";
        if (count > ROWS) {
            footer = (offset + 1).toString() + "-" + (offset + visible).toString() + "/" + count
                + (r.finished ? "  START/BACK" : "  BACK");
        }
        dc.setColor(Graphics.COLOR_DK_GRAY, Graphics.COLOR_TRANSPARENT);
        dc.drawText(cx, (h * 0.89f).toNumber(), Graphics.FONT_XTINY, footer, vc);
    }
}

class SummaryDelegate extends WatchUi.BehaviorDelegate {

    private var _round as Round;
    private var _view as SummaryView;

    public function initialize(round as Round, view as SummaryView) {
        BehaviorDelegate.initialize();
        _round = round;
        _view = view;
    }

    public function onNextPage() as Boolean {
        _view.scroll(1);
        return true;
    }

    public function onPreviousPage() as Boolean {
        _view.scroll(-1);
        return true;
    }

    public function onSelect() as Boolean {
        if (_round.finished) {
            WatchUi.popView(WatchUi.SLIDE_IMMEDIATE);
            $.app().returnToHome(true);
            return true;
        }
        return false;
    }

    public function onBack() as Boolean {
        if (_round.finished) {
            WatchUi.popView(WatchUi.SLIDE_IMMEDIATE);
            $.app().returnToHome(false);
            return true;
        }
        WatchUi.popView(WatchUi.SLIDE_RIGHT);
        return true;
    }
}
