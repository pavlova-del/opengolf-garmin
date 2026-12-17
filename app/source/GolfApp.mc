import Toybox.Activity;
import Toybox.Application;
import Toybox.Attention;
import Toybox.Lang;
import Toybox.Position;
import Toybox.WatchUi;

//! Shown in the round menu and About screen.
//! Bump it with the version you enter when uploading to the Connect IQ store.
const APP_VERSION = "3.0.1";

//! True while the distance or map screen is on top, i.e. not mid-menu or mid-score.
var mainScreenShown as Boolean = false;

//! GPS rangefinder, hole maps, and scorecard for any golf course worldwide.
//! The glance shares this class but gets its own small slice of memory, so
//! nothing here may build app-only objects at startup: the round is created in
//! getInitialView(), which the glance never calls.
class GolfApp extends Application.AppBase {

    private var _round as Object?;
    public var lastPos as Array<Double>?;
    public var lastQuality as Number = Position.QUALITY_NOT_AVAILABLE;

    public function initialize() {
        AppBase.initialize();
    }

    public function getRound() as Object? {
        return _round;
    }

    (:typecheck(false))
    public function onStop(state as Dictionary?) as Void {
        Position.enableLocationEvents(Position.LOCATION_DISABLE, null);
        var round = _round as Round?;
        if (round != null) {
            round.persist();
        }
    }

    (:typecheck(false))
    public function onSettingsChanged() as Void {
        WatchUi.requestUpdate();
    }

    //! Each GPS fix: remember latest coordinates, update the round, auto-select
    //! cached course/hole at start, and advance once settled on the next tee.
    (:typecheck(false))
    public function onPosition(info as Position.Info) as Void {
        lastQuality = info.accuracy;
        var loc = info.position;
        if (loc != null && lastQuality >= Position.QUALITY_LAST_KNOWN) {
            var rads = loc.toRadians();
            if (rads[0] > -1.58d && rads[0] < 1.58d && !(rads[0] == 0.0d && rads[1] == 0.0d)) {
                lastPos = rads;
            }
        }
        var round = _round as Round?;
        if (round == null) {
            WatchUi.requestUpdate();
            return;
        }
        round.onPosition(info);
        var here = round.startOnNearestCourse();
        var start = round.startOnNearestHole();
        if (here != null && start != null) {
            $.toast(here + " H" + round.course.holeNumber(start));
        } else if (here != null) {
            $.toast(here);
        } else if (start != null) {
            $.toast("Hole " + round.course.holeNumber(start));
        }
        if (mainScreenShown) {
            var done = round.checkAdvance();
            if (done != null) {
                $.onHoleAdvanced(round, done);
            }
        }
        WatchUi.requestUpdate();
    }

    //! Start a round on a newly loaded course (from WelcomeView / CourseBrowser).
    (:typecheck(false))
    public function openCourse(course as Course) as Void {
        var round = new $.Round(course);
        if (lastPos != null) {
            round.pos = lastPos;
            round.quality = lastQuality;
        }
        _round = round;
        if (!round.isRecording()) {
            $.toast("Not recording: watch is busy");
        }
        WatchUi.switchToView(new $.DistanceView(round), new $.DistanceDelegate(round), WatchUi.SLIDE_IMMEDIATE);
    }

    //! Return to the home screen after finishing a round, re-enabling GPS so
    //! the user can pick or download another course without restarting the app.
    (:typecheck(false))
    public function returnToHome(openCourses as Boolean) as Void {
        _round = null;
        Position.enableLocationEvents(Position.LOCATION_CONTINUOUS, method(:onPosition));
        WatchUi.switchToView(new $.WelcomeView(), new $.WelcomeDelegate(), WatchUi.SLIDE_IMMEDIATE);
        if (openCourses) {
            $.showCourseManager(null);
        }
    }

    //! Score so far on the watch face's glance loop; see GolfGlance.
    (:glance)
    public function getGlanceView() as [GlanceView] or [GlanceView, GlanceViewDelegate] or Null {
        return [new $.GolfGlance()];
    }

    //! The round starts here rather than in onStart(), which also runs for the
    //! glance, where the course and round classes don't exist.
    (:typecheck(false))
    public function getInitialView() as [Views] or [Views, InputDelegates] {
        Position.enableLocationEvents(Position.LOCATION_CONTINUOUS, method(:onPosition));
        var fallbackPos = $.readWatchFallbackPos();
        if (fallbackPos != null) {
            lastPos = fallbackPos;
            if (lastQuality < Position.QUALITY_LAST_KNOWN) {
                lastQuality = Position.QUALITY_LAST_KNOWN;
            }
        }
        // Only auto-resume a round if one was actually in progress (saved courseId).
        // After finishing a round, open the home screen so the user can pick any course.
        var savedId = Storage.getValue("courseId");
        var course = savedId instanceof String ? CourseStore.loadCourse(savedId) : null;
        if (course == null) {
            return [new $.WelcomeView(), new $.WelcomeDelegate()];
        }
        var round = new $.Round(course);
        if (lastPos != null) {
            round.pos = lastPos;
            round.quality = lastQuality;
        }
        _round = round;
        if (!round.isRecording()) {
            $.toast("Not recording: watch is busy");
        }
        return [new $.DistanceView(round), new $.DistanceDelegate(round)];
    }
}

//! Read any cached watch GPS coordinates (Position.getInfo or last Activity location)
//! so Find Nearby works indoors before a fresh satellite lock completes.
function readWatchFallbackPos() as Array<Double>? {
    var initInfo = Position.getInfo();
    var initLoc = initInfo != null ? initInfo.position : null;
    if (initLoc != null) {
        var rads = initLoc.toRadians();
        if (rads[0] > -1.58d && rads[0] < 1.58d && !(rads[0] == 0.0d && rads[1] == 0.0d)) {
            return rads;
        }
    }
    var actInfo = Activity.getActivityInfo();
    var actLoc = actInfo != null ? actInfo.currentLocation : null;
    if (actLoc != null) {
        var rads2 = actLoc.toRadians();
        if (rads2[0] > -1.58d && rads2[0] < 1.58d && !(rads2[0] == 0.0d && rads2[1] == 0.0d)) {
            return rads2;
        }
    }
    return null;
}

function app() as GolfApp {
    return Application.getApp() as GolfApp;
}
