import Toybox.Graphics;
import Toybox.Lang;
import Toybox.WatchUi;

//! Step-by-step score entry for one hole: score, putts, fairway, penalties.
//! Steps index directly into the score entry (SC_* constants). The score is your
//! total for the hole, putts included, and starts from the strokes you counted.
class ScoreView extends WatchUi.View {

    private const LABELS = ["SCORE", "PUTTS", "FAIRWAY", "PENALTIES"];
    private const FAIRWAYS = ["-", "HIT", "LEFT", "RIGHT"];
    private const RESULTS = ["Albatross", "Eagle", "Birdie", "Par", "Bogey", "Double", "Triple"];
    private const MAX_PUTTS = 9;

    public var step as Number = SC_STROKES;
    public var values as Array<Number>;
    private var _holeNum as Number;
    private var _par as Number;
    //! Strokes you counted on this hole, and whether the score still follows them.
    private var _counted as Number;
    private var _auto as Boolean;

    public function initialize(round as Round, hole as Number) {
        View.initialize();
        _holeNum = round.course.holeNumber(hole);
        _par = round.course.par(hole);
        _counted = round.countOn(hole);
        var existing = round.scores[hole];
        _auto = existing == null && _counted > 0;
        var score = _auto ? $.autoStrokes(_counted, 0) : _par;
        values = existing != null
            ? [existing[0], existing[1], existing[2], existing[3]]
            : [score, maxPutts(score) < 2 ? maxPutts(score) : 2, _par > 3 ? FW_HIT : FW_NA, 0];
    }

    //! UP (+1) / DOWN (-1) on the current step.
    public function adjust(delta as Number) as Void {
        if (step == SC_STROKES) {
            // Changing the score by hand stops it following the counted strokes,
            // and a lower score takes the putts down with it.
            _auto = false;
            values[SC_STROKES] = clamp(values[SC_STROKES] + delta, 1, 15);
            values[SC_PUTTS] = clamp(values[SC_PUTTS], 0, maxPutts(values[SC_STROKES]));
        } else if (step == SC_PUTTS) {
            // More putts than the score allows means the count was short (a
            // forgotten press on the green, say): the score rises to fit.
            values[SC_PUTTS] = clamp(values[SC_PUTTS] + delta, 0, MAX_PUTTS);
            values[SC_STROKES] = fitPutts(values[SC_STROKES]);
        } else if (step == SC_FAIRWAY) {
            // Cycle HIT -> LEFT -> RIGHT.
            values[SC_FAIRWAY] = (values[SC_FAIRWAY] - FW_HIT + delta + 3) % 3 + FW_HIT;
        } else {
            values[SC_PENALTIES] = clamp(values[SC_PENALTIES] + delta, 0, 9);
            // Penalty strokes aren't hit, so they never got counted: add them on.
            if (_auto) {
                values[SC_STROKES] = fitPutts($.autoStrokes(_counted, values[SC_PENALTIES]));
            }
        }
        WatchUi.requestUpdate();
    }

    //! Advance a step; true when there are no more steps.
    public function next() as Boolean {
        step += (step == SC_PUTTS && _par <= 3) ? 2 : 1;
        WatchUi.requestUpdate();
        return step > SC_PENALTIES;
    }

    //! Go back a step; true when already on the first step.
    public function prev() as Boolean {
        if (step == SC_STROKES) {
            return true;
        }
        step -= (step == SC_PENALTIES && _par <= 3) ? 2 : 1;
        WatchUi.requestUpdate();
        return false;
    }

    public function onUpdate(dc as Dc) as Void {
        var w = dc.getWidth();
        var h = dc.getHeight();
        var cx = w / 2;
        var vc = Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER;
        dc.setColor(Graphics.COLOR_BLACK, Graphics.COLOR_BLACK);
        dc.clear();

        dc.setColor(Graphics.COLOR_WHITE, Graphics.COLOR_TRANSPARENT);
        dc.drawText(cx, (h * 0.15f).toNumber(), Graphics.FONT_TINY, "HOLE " + _holeNum + "  PAR " + _par, vc);

        dc.setColor(Graphics.COLOR_GREEN, Graphics.COLOR_TRANSPARENT);
        dc.drawText(cx, (h * 0.29f).toNumber(), Graphics.FONT_SMALL, LABELS[step], vc);

        dc.setColor(Graphics.COLOR_WHITE, Graphics.COLOR_TRANSPARENT);
        var valY = (h * 0.51f).toNumber();
        if (step == SC_FAIRWAY) {
            dc.drawText(cx, valY, Graphics.FONT_LARGE, FAIRWAYS[values[SC_FAIRWAY]], vc);
        } else {
            var numFont = h <= 220 ? Graphics.FONT_NUMBER_HOT : Graphics.FONT_NUMBER_THAI_HOT;
            dc.drawText(cx, valY, numFont, values[step].toString(), vc);
        }

        if (step == SC_STROKES) {
            var k = values[SC_STROKES] - _par + 3;
            var result = $.toParString(values[SC_STROKES] - _par);
            if (values[SC_STROKES] == 1) {
                result = "Hole in one";
            } else if (k >= 0 && k < RESULTS.size()) {
                result = RESULTS[k];
            }
            dc.setColor(Graphics.COLOR_LT_GRAY, Graphics.COLOR_TRANSPARENT);
            dc.drawText(cx, (h * 0.71f).toNumber(), Graphics.FONT_XTINY, result, vc);
            dc.setColor(Graphics.COLOR_DK_GRAY, Graphics.COLOR_TRANSPARENT);
            dc.drawText(cx, (h * 0.79f).toNumber(), Graphics.FONT_XTINY, _auto ? "counted " + _counted + ", incl. putts" : "total, incl. putts", vc);
        }

        // Progress dots for the steps that apply to this hole.
        var steps = _par > 3 ? [0, 1, 2, 3] : [0, 1, 3];
        var dotStep = (w * 0.06f).toNumber();
        var dotR = (w * 0.015f).toNumber();
        if (dotR < 3) {
            dotR = 3;
        }
        var x = cx - (steps.size() - 1) * dotStep / 2;
        var dotY = (h * 0.88f).toNumber();
        for (var s = 0; s < steps.size(); s++) {
            dc.setColor(steps[s] == step ? Graphics.COLOR_GREEN : Graphics.COLOR_DK_GRAY, Graphics.COLOR_TRANSPARENT);
            dc.fillCircle(x + s * dotStep, dotY, dotR);
        }
    }

    //! Putts must leave at least one other stroke, except for a hole in one.
    private function maxPutts(score as Number) as Number {
        return score > 1 ? score - 1 : 0;
    }

    //! A score big enough for the putts entered: at least one stroke more.
    private function fitPutts(score as Number) as Number {
        var least = values[SC_PUTTS] + 1;
        return score >= least || values[SC_PUTTS] == 0 ? score : least;
    }

    private function clamp(v as Number, lo as Number, hi as Number) as Number {
        return v < lo ? lo : (v > hi ? hi : v);
    }
}

//! A hole's score from the strokes you counted (putts included) plus any penalty
//! strokes, which add to the score without being hit.
function autoStrokes(counted as Number, penalties as Number) as Number {
    var total = counted + penalties;
    return total < 1 ? 1 : (total > 15 ? 15 : total);
}

//! UP/DOWN adjust, START confirms the step (saving after the last), BACK steps back or cancels.
class ScoreDelegate extends WatchUi.BehaviorDelegate {

    private var _round as Round;
    private var _view as ScoreView;
    private var _hole as Number;

    public function initialize(round as Round, view as ScoreView, hole as Number) {
        BehaviorDelegate.initialize();
        _round = round;
        _view = view;
        _hole = hole;
    }

    public function onPreviousPage() as Boolean {
        _view.adjust(1);
        return true;
    }

    public function onNextPage() as Boolean {
        _view.adjust(-1);
        return true;
    }

    public function onSelect() as Boolean {
        if (_view.next()) {
            _round.saveHole(_hole, _view.values);
            WatchUi.popView(WatchUi.SLIDE_RIGHT);
            // Every hole scored (whichever you started on): offer to finish.
            if (_round.allScored()) {
                $.showFinishMenu(_round);
            } else if (_hole == _round.hole && _round.course.count() > 1) {
                // Move on to the next hole once you finish scoring the current one.
                _round.setHole(_hole + 1);
                $.toast("Hole " + _round.course.holeNumber(_round.hole));
            }
        }
        return true;
    }

    public function onBack() as Boolean {
        if (_view.prev()) {
            WatchUi.popView(WatchUi.SLIDE_RIGHT);
        }
        return true;
    }

    public function onMenu() as Boolean {
        return true;
    }
}
