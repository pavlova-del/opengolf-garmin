import Toybox.Application;
import Toybox.Attention;
import Toybox.Graphics;
import Toybox.Lang;
import Toybox.Position;
import Toybox.WatchUi;

//! Main screen: hole, par, and back / middle / front distances in metres or yards.
class DistanceView extends WatchUi.View {

    private var _round as Round;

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

    public function onUpdate(dc as Dc) as Void {
        var r = _round;
        var i = r.hole;
        var w = dc.getWidth();
        var h = dc.getHeight();
        var cx = w / 2;
        var vc = Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER;

        dc.setColor(Graphics.COLOR_BLACK, Graphics.COLOR_BLACK);
        dc.clear();

        // GPS quality dot at the top.
        dc.setColor($.gpsQualityColor(r.quality), Graphics.COLOR_TRANSPARENT);
        dc.fillCircle(cx, (h * 0.05f).toNumber(), (w * 0.02f).toNumber() + 1);

        dc.setColor(Graphics.COLOR_WHITE, Graphics.COLOR_TRANSPARENT);
        var title = "HOLE " + r.course.holeNumber(i) + "  PAR " + r.course.par(i);
        var scored = r.scores[i];
        if (scored != null) {
            title += " (" + scored[SC_STROKES] + ")";
        }
        dc.drawText(cx, (h * 0.15f).toNumber(), Graphics.FONT_TINY, title, vc);

        var back = $.distanceTo(r.pos, r.course.point(i, "b"));
        var mid = $.distanceTo(r.pos, r.course.point(i, "m"));
        var front = $.distanceTo(r.pos, r.course.point(i, "f"));

        var labelDx = (w * 0.26f).toNumber();
        var backY = (h * 0.30f).toNumber();
        var midY = (h * 0.51f).toNumber();
        var frontY = (h * 0.72f).toNumber();

        dc.setColor(Graphics.COLOR_LT_GRAY, Graphics.COLOR_TRANSPARENT);
        dc.drawText(cx - labelDx, backY, Graphics.FONT_XTINY, "B", vc);
        dc.drawText(cx - labelDx, frontY, Graphics.FONT_XTINY, "F", vc);
        dc.drawText(cx, backY, Graphics.FONT_NUMBER_MILD, $.formatDist(back), vc);
        dc.drawText(cx, frontY, Graphics.FONT_NUMBER_MILD, $.formatDist(front), vc);

        var midFont = h <= 220 ? Graphics.FONT_NUMBER_HOT : Graphics.FONT_NUMBER_THAI_HOT;
        dc.setColor(Graphics.COLOR_WHITE, Graphics.COLOR_TRANSPARENT);
        dc.drawText(cx, midY, midFont, $.formatDist(mid), vc);

        dc.setColor(Graphics.COLOR_DK_GRAY, Graphics.COLOR_TRANSPARENT);
        dc.drawText(cx + (w * 0.36f).toNumber(), midY, Graphics.FONT_XTINY, $.unitShort(), vc);

        // Bottom line: live shot distance & stroke count on this hole, else round score, else course name.
        var t = $.totals(r.course.pars(), r.scores);
        var count = r.countOn(i);
        var status = "";
        if (count > 0) {
            var shotM = r.lastShotDistanceM();
            if (shotM != null && shotM >= 5) {
                status = "#" + count + "  Shot " + $.formatDist(shotM) + " " + $.unitShort();
            } else {
                status = count + (count == 1 ? " stroke" : " strokes");
            }
        } else if ((t[:thru] as Number) > 0) {
            status = $.toParString(t[:strokes] - t[:par]) + " thru " + t[:thru];
        } else {
            status = r.course.label();
        }
        dc.setColor(Graphics.COLOR_LT_GRAY, Graphics.COLOR_TRANSPARENT);
        dc.drawText(cx, (h * 0.88f).toNumber(), Graphics.FONT_XTINY, status, vc);
    }
}

function gpsQualityColor(q as Number) as Graphics.ColorType {
    if (q >= Position.QUALITY_GOOD) {
        return Graphics.COLOR_GREEN;
    } else if (q == Position.QUALITY_USABLE) {
        return Graphics.COLOR_YELLOW;
    } else if (q >= Position.QUALITY_LAST_KNOWN) {
        return Graphics.COLOR_RED;
    }
    return Graphics.COLOR_DK_GRAY;
}

//! UP/DOWN show the hole map, START counts a stroke, BACK or hold UP opens the round menu.
class DistanceDelegate extends WatchUi.BehaviorDelegate {

    private var _round as Round;

    public function initialize(round as Round) {
        BehaviorDelegate.initialize();
        _round = round;
    }

    public function onNextPage() as Boolean {
        $.showMap(_round, WatchUi.SLIDE_UP);
        return true;
    }

    public function onPreviousPage() as Boolean {
        $.showMap(_round, WatchUi.SLIDE_DOWN);
        return true;
    }

    //! Every stroke, putts included. A stroke on another hole's tee moves you there first.
    public function onSelect() as Boolean {
        var done = _round.addStroke();
        $.buzz(50, 120);
        if (done != null) {
            $.onHoleAdvanced(_round, done);
        }
        WatchUi.requestUpdate();
        return true;
    }

    public function onMenu() as Boolean {
        $.showRoundMenu(_round);
        return true;
    }

    //! BACK would exit the app and lose the recording, so route it to the menu.
    public function onBack() as Boolean {
        $.showRoundMenu(_round);
        return true;
    }
}

function showRoundMenu(round as Round) as Void {
    var holeNum = round.course.holeNumber(round.hole);
    var menu = new WatchUi.Menu2({:title => "OpenGolf"});
    menu.addItem(new WatchUi.MenuItem("Resume", null, :resume, null));
    menu.addItem(new WatchUi.MenuItem("Score hole " + holeNum, null, :score, null));
    var count = round.countOn(round.hole);
    if (count > 0) {
        menu.addItem(new WatchUi.MenuItem("Remove a stroke", "Counted " + count + " on this hole", :undo, null));
    }
    menu.addItem(new WatchUi.MenuItem("Change hole", "Hole " + holeNum, :hole, null));
    if (!round.course.hasMaps && $.getStringProp("apiBaseUrl").length() > 0) {
        menu.addItem(new WatchUi.MenuItem("Download Maps", "Fetch vector hole maps", :refresh_maps, null));
    }
    menu.addItem(new WatchUi.MenuItem("Courses", round.course.label(), :course, null));
    menu.addItem(new WatchUi.MenuItem("Scorecard", null, :card, null));
    menu.addItem(new WatchUi.MenuItem("Finish round", null, :finish, null));
    menu.addItem(new WatchUi.MenuItem("About", "v" + APP_VERSION, :about, null));
    WatchUi.pushView(menu, new $.RoundMenuDelegate(round), WatchUi.SLIDE_UP);
}

class RoundMenuDelegate extends WatchUi.Menu2InputDelegate {

    private var _round as Round;

    public function initialize(round as Round) {
        Menu2InputDelegate.initialize();
        _round = round;
    }

    public function onSelect(item as MenuItem) as Void {
        var id = item.getId();
        if (id == :score) {
            var view = new $.ScoreView(_round, _round.hole);
            WatchUi.switchToView(view, new $.ScoreDelegate(_round, view, _round.hole), WatchUi.SLIDE_LEFT);
        } else if (id == :undo) {
            _round.removeStroke();
            WatchUi.popView(WatchUi.SLIDE_DOWN);
            $.toast(_round.countOn(_round.hole) + " strokes");
        } else if (id == :refresh_maps) {
            var flow = new $.CourseDownloadFlow(_round);
            flow.startDownload({"id" => _round.course.id, "name" => _round.course.name});
        } else if (id == :course) {
            WatchUi.popView(WatchUi.SLIDE_DOWN);
            $.showCourseManager(_round);
        } else if (id == :hole) {
            var menu = new WatchUi.Menu2({:title => "Hole"});
            for (var i = 0; i < _round.course.count(); i++) {
                var sub = "Par " + _round.course.par(i);
                var scored = _round.scores[i];
                if (scored != null) {
                    sub += " - " + scored[SC_STROKES];
                }
                menu.addItem(new WatchUi.MenuItem("Hole " + _round.course.holeNumber(i), sub, i, null));
            }
            menu.setFocus(_round.hole);
            WatchUi.switchToView(menu, new $.HoleMenuDelegate(_round), WatchUi.SLIDE_LEFT);
        } else if (id == :card) {
            var view = new $.SummaryView(_round);
            WatchUi.switchToView(view, new $.SummaryDelegate(_round, view), WatchUi.SLIDE_LEFT);
        } else if (id == :finish) {
            WatchUi.popView(WatchUi.SLIDE_DOWN);
            $.showFinishMenu(_round);
        } else if (id == :about) {
            var view = new $.AboutView();
            WatchUi.switchToView(view, new $.AboutDelegate(), WatchUi.SLIDE_LEFT);
        } else {
            WatchUi.popView(WatchUi.SLIDE_DOWN);
        }
    }
}

function showFinishMenu(round as Round) as Void {
    var menu = new WatchUi.Menu2({:title => "Finish round?"});
    menu.addItem(new WatchUi.MenuItem("Save", "Save activity", :save, null));
    menu.addItem(new WatchUi.MenuItem("Discard", "Delete activity", :discard, null));
    menu.addItem(new WatchUi.MenuItem("Cancel", null, :cancel, null));
    WatchUi.pushView(menu, new $.FinishMenuDelegate(round), WatchUi.SLIDE_UP);
}

class FinishMenuDelegate extends WatchUi.Menu2InputDelegate {

    private var _round as Round;

    public function initialize(round as Round) {
        Menu2InputDelegate.initialize();
        _round = round;
    }

    public function onSelect(item as MenuItem) as Void {
        var id = item.getId();
        if (id == :save || id == :discard) {
            _round.finish(id == :save);
            var view = new $.SummaryView(_round);
            WatchUi.switchToView(view, new $.SummaryDelegate(_round, view), WatchUi.SLIDE_LEFT);
        } else {
            WatchUi.popView(WatchUi.SLIDE_DOWN);
        }
    }
}

class HoleMenuDelegate extends WatchUi.Menu2InputDelegate {

    private var _round as Round;

    public function initialize(round as Round) {
        Menu2InputDelegate.initialize();
        _round = round;
    }

    public function onSelect(item as MenuItem) as Void {
        _round.setHole(item.getId() as Number);
        WatchUi.popView(WatchUi.SLIDE_RIGHT);
    }
}

//! You've moved on to another hole: buzz, and ask for the finished hole's score if it's missing.
function onHoleAdvanced(round as Round, done as Number) as Void {
    $.buzz(60, 300);
    if (round.scores[done] == null) {
        var view = new $.ScoreView(round, done);
        WatchUi.pushView(view, new $.ScoreDelegate(round, view, done), WatchUi.SLIDE_LEFT);
    } else {
        $.toast("Hole " + round.course.holeNumber(round.hole));
    }
}

function toast(message as String) as Void {
    if (WatchUi has :showToast) {
        WatchUi.showToast(message, null);
    }
}

//! A short buzz, where the watch supports it.
function buzz(strength as Number, milliseconds as Number) as Void {
    if (Attention has :vibrate) {
        Attention.vibrate([new Attention.VibeProfile(strength, milliseconds)]);
    }
}
