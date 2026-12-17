import Toybox.Activity;
import Toybox.ActivityRecording;
import Toybox.Application;
import Toybox.FitContributor;
import Toybox.Lang;
import Toybox.Position;

//! Index into a per-hole score entry: [strokes, putts, fairway, penalties].
enum {
    SC_STROKES,
    SC_PUTTS,
    SC_FAIRWAY,
    SC_PENALTIES
}

//! Fairway result, as stored in SC_FAIRWAY and the FIT lap field.
enum {
    FW_NA,
    FW_HIT,
    FW_LEFT,
    FW_RIGHT
}

//! The round in progress: current hole, strokes counted so far, scores, GPS fix
//! and FIT recording. It all survives the app closing or crashing via Storage.
class Round {

    public var course as Course;
    public var hole as Number = 0;
    public var scores as Array<Array<Number>?>;
    public var pos as Array<Double>?;
    public var quality as Number = Position.QUALITY_NOT_AVAILABLE;
    public var finished as Boolean = false;
    //! Position where the most recent stroke on the current hole was counted.
    public var lastShotPos as Array<Double>?;
    public var lastShotHole as Number = -1;
    //! Strokes counted with START on each hole, putts included.
    private var _counts as Array<Number>;
    private var _advance as AdvanceDetector;

    private var _session as ActivityRecording.Session?;
    private var _lapFields as Array<FitContributor.Field> = [];
    private var _sessionFields as Array<FitContributor.Field> = [];
    //! Hole and number of the stroke just counted, written to one FIT record then cleared.
    private var _strokeFields as Array<FitContributor.Field> = [];
    private var _strokeHold as Number = 0;
    private var _located as Boolean = false;

    public function initialize(c as Course) {
        course = c;
        _advance = new $.AdvanceDetector();
        _counts = zeros(c.count());
        var saved = Storage.getValue("scores");
        var savedCourse = Storage.getValue("courseId");
        // Only pick up where you left off if it was a round at this course.
        var sameCourse = savedCourse instanceof String && savedCourse.equals(c.id);
        if (saved instanceof Array && saved.size() == c.count() && sameCourse) {
            scores = saved as Array<Array<Number>?>;
            var h = Storage.getValue("hole");
            hole = (h instanceof Number && h >= 0 && h < c.count()) ? h : 0;
            var counts = Storage.getValue("counts");
            if (counts instanceof Array && counts.size() == c.count()) {
                _counts = counts as Array<Number>;
            }
        } else {
            scores = new [c.count()] as Array<Array<Number>?>;
        }
        startRecording();
    }

    //! Start again at another course. Only valid before anything is scored.
    public function switchCourse(nextCourse as Course) as Void {
        course = nextCourse;
        scores = new [course.count()] as Array<Array<Number>?>;
        _counts = zeros(course.count());
        hole = 0;
        lastShotPos = null;
        lastShotHole = -1;
        _advance.reset();
        _located = false;
        CourseStore.setActiveCourseId(course.id);
        persist();
    }

    //! Reload the current course object in place (e.g. after downloading hole maps mid-round).
    public function refreshCourse(updated as Course) as Void {
        if (updated.id.equals(course.id) && updated.count() == course.count()) {
            course = updated;
        }
    }

    //! True when no hole has been scored and no stroke counted, so switching course is safe.
    public function isEmpty() as Boolean {
        for (var i = 0; i < scores.size(); i++) {
            if (scores[i] != null || _counts[i] > 0) {
                return false;
            }
        }
        return true;
    }

    //! Strokes counted on a hole so far.
    public function countOn(i as Number) as Number {
        if (i < 0 || i >= _counts.size()) {
            return 0;
        }
        return _counts[i];
    }

    //! START: one more stroke. If you've finished this hole and are standing on
    //! another unplayed hole's tee, that's your tee shot there, so move to that
    //! hole first. Returns the hole just finished when that happens, else null.
    public function addStroke() as Number? {
        var done = null;
        var p = pos;
        var next = nextTee();
        if (p != null && next != null && (_advance.reached || scores[hole] != null)) {
            var toGreen = $.distanceTo(p, course.point(hole, "m"));
            if (next[1] <= STROKE_ADVANCE_M && (toGreen == null || next[1] < toGreen)) {
                done = hole;
                setHole(next[0]);
            }
        }
        _counts[hole] += 1;
        if (p != null) {
            lastShotPos = [p[0], p[1]] as Array<Double>;
            lastShotHole = hole;
        }
        setStrokeFields(course.holeNumber(hole), _counts[hole], 0);
        persist();
        return done;
    }

    //! Live metres walked from the most recent stroke on the current hole, or null.
    public function lastShotDistanceM() as Number? {
        if (lastShotPos == null || lastShotHole != hole || pos == null) {
            return null;
        }
        return $.distanceBetweenRad(pos, lastShotPos);
    }

    //! Take back the last stroke on this hole. The activity can't be rewritten, so
    //! the stroke is written again flagged as undone for round_history.py.
    public function removeStroke() as Void {
        if (_counts[hole] > 0) {
            setStrokeFields(course.holeNumber(hole), _counts[hole], 1);
            _counts[hole] -= 1;
            if (_counts[hole] == 0 && lastShotHole == hole) {
                lastShotPos = null;
                lastShotHole = -1;
            }
            persist();
        }
    }

    //! The nearest teeing strip of a hole you haven't played yet: [hole, metres], or null.
    private function nextTee() as [Number, Number]? {
        var p = pos;
        if (p == null) {
            return null;
        }
        var best = null;
        for (var i = 0; i < course.count(); i++) {
            if (i == hole || scores[i] != null || _counts[i] > 0) {
                continue;
            }
            var d = course.teeStripDistance(p, i);
            if (d != null && (best == null || d < best[1])) {
                best = [i, d];
            }
        }
        return best;
    }

    public function onPosition(info as Position.Info) as Void {
        quality = info.accuracy;
        var location = info.position;
        if (location != null && quality >= Position.QUALITY_POOR) {
            var rads = location.toRadians();
            if (isValidRadians(rads)) {
                pos = rads;
            }
        }
        // A stroke sits on the FIT record stream for a couple of samples, then clears.
        if (_strokeHold > 0) {
            _strokeHold--;
            if (_strokeHold == 0) {
                setStrokeFields(0, 0, 0);
            }
        }
    }

    //! Guard against Garmin's uninitialized 0,0 or 180,180 sentinel fixes.
    private function isValidRadians(rads as Array<Double>) as Boolean {
        var lat = rads[0];
        var lon = rads[1];
        if (lat < -1.58d || lat > 1.58d || lon < -3.15d || lon > 3.15d) {
            return false;
        }
        return !(lat == 0.0d && lon == 0.0d);
    }

    //! On the first fix, switch to whichever cached course you're at if the round is empty.
    //! Returns the switched course label, or null.
    public function startOnNearestCourse() as String? {
        var p = pos;
        if (_located || p == null || !isEmpty()) {
            return null;
        }
        var near = CourseStore.findNearestCached(p, AT_COURSE_M);
        if (near == null) {
            return null;
        }
        var nearId = near["id"] as String;
        if (nearId.equals(course.id)) {
            return null;
        }
        var loaded = CourseStore.loadCourse(nearId);
        if (loaded == null) {
            return null;
        }
        switchCourse(loaded);
        return loaded.label();
    }

    //! On the first fix after opening the app, jump to the hole you're standing on,
    //! so starting at the 10th or restarting mid-round lands in the right place.
    //! Returns the hole moved to, or null. Holes already scored are left alone.
    public function startOnNearestHole() as Number? {
        var p = pos;
        if (_located || p == null) {
            return null;
        }
        _located = true;
        var best = -1;
        var bestDistance = 0;
        for (var i = 0; i < course.count(); i++) {
            if (scores[i] != null) {
                continue;
            }
            var toTee = course.teeStripDistance(p, i);
            var toGreen = $.distanceTo(p, course.point(i, "m"));
            var d = null;
            if (toTee != null && toGreen != null) {
                d = toGreen < toTee ? toGreen : toTee;
            } else if (toTee != null) {
                d = toTee;
            } else if (toGreen != null) {
                d = toGreen;
            }
            if (d != null && (best < 0 || d < bestDistance)) {
                best = i;
                bestDistance = d;
            }
        }
        // Far from every hole (at home, say): leave the hole alone.
        if (best < 0 || best == hole || bestDistance > NEAR_HOLE_M) {
            return null;
        }
        setHole(best);
        return best;
    }

    //! Every hole has a score.
    public function allScored() as Boolean {
        for (var i = 0; i < scores.size(); i++) {
            if (scores[i] == null) {
                return false;
            }
        }
        return true;
    }

    private function setStrokeFields(holeNumber as Number, stroke as Number, undone as Number) as Void {
        if (_strokeFields.size() == 3) {
            _strokeFields[0].setData(holeNumber);
            _strokeFields[1].setData(stroke);
            _strokeFields[2].setData(undone);
            _strokeHold = holeNumber > 0 ? 2 : 0;
        }
    }

    public function setHole(i as Number) as Void {
        var n = course.count();
        if (n == 0) {
            return;
        }
        hole = (i + n) % n;
        if (lastShotHole != hole) {
            lastShotPos = null;
            lastShotHole = -1;
        }
        _advance.reset();
        persist();
    }

    //! Call on each GPS fix. Once you've finished this hole (been to its green, or
    //! scored it) and settled on the tee of a hole you haven't played, move there.
    //! Any unplayed hole counts, not just the next number, so playing out of order
    //! works. Returns the hole just finished, or null.
    public function checkAdvance() as Number? {
        if (!$.isAutoAdvanceEnabled()) {
            return null;
        }
        var p = pos;
        var next = nextTee();
        if (p == null || finished || next == null) {
            return null;
        }
        var toGreen = $.distanceTo(p, course.point(hole, "m"));
        if (toGreen == null) {
            return null;
        }
        if (scores[hole] != null) {
            _advance.reached = true;
        }
        if (!_advance.update(toGreen, next[1])) {
            return null;
        }
        var done = hole;
        setHole(next[0]);
        return done;
    }

    //! Store a hole's score and write its FIT lap the first time. You stay on the
    //! hole: walking onto the next tee (or your first stroke there) moves you on.
    public function saveHole(i as Number, entry as Array<Number>) as Void {
        var isNew = scores[i] == null;
        scores[i] = entry;
        var session = _session;
        if (isNew && session != null) {
            setLapFields([course.holeNumber(i), entry[SC_STROKES], entry[SC_PUTTS], entry[SC_FAIRWAY],
                          entry[SC_PENALTIES], _counts[i]]);
            session.addLap();
            // Zero them again, or stopping the recording writes a closing lap that
            // repeats this hole.
            setLapFields([0, 0, 0, 0, 0, 0]);
        }
        persist();
    }

    private function setLapFields(values as Array<Number>) as Void {
        for (var k = 0; k < _lapFields.size(); k++) {
            _lapFields[k].setData(values[k]);
        }
    }

    //! Stop recording and clear the stored round. Scores stay in memory for the summary.
    public function finish(save as Boolean) as Void {
        Position.enableLocationEvents(Position.LOCATION_DISABLE, null);
        var session = _session;
        if (session != null) {
            var t = totals(course.pars(), scores);
            var values = [t[:strokes], t[:putts], t[:fwHit], t[:gir]] as Array<Number>;
            for (var k = 0; k < _sessionFields.size(); k++) {
                _sessionFields[k].setData(values[k]);
            }
            session.stop();
            if (save) {
                session.save();
            } else {
                session.discard();
            }
            _session = null;
        }
        finished = true;
        Storage.deleteValue("scores");
        Storage.deleteValue("counts");
        Storage.deleteValue("hole");
        Storage.deleteValue("courseId");
        Storage.deleteValue("course");
        Storage.deleteValue("courseName");
        Storage.deleteValue("thru");
        Storage.deleteValue("toPar");
    }

    public function persist() as Void {
        if (!finished) {
            Storage.setValue("scores", scores as Array<Application.Storage.ValueType>);
            Storage.setValue("counts", _counts as Array<Application.Storage.ValueType>);
            Storage.setValue("hole", hole);
            Storage.setValue("courseId", course.id);
            Storage.setValue("courseName", course.label());
            // Two numbers the glance can read without loading the course.
            var t = totals(course.pars(), scores);
            Storage.setValue("thru", t[:thru]);
            Storage.setValue("toPar", t[:strokes] - t[:par]);
        }
    }

    //! Drop the activity recording but keep the saved round, as if the app had
    //! closed mid-round. The tests use it to check a round survives a restart.
    public function discardRecording() as Void {
        var session = _session;
        if (session != null) {
            session.stop();
            session.discard();
            _session = null;
        }
    }

    //! True when the round is being recorded as an activity.
    public function isRecording() as Boolean {
        return _session != null;
    }

    //! Starts the activity. If the watch is already recording something else,
    //! createSession throws: the round still works, it just isn't recorded.
    private function startRecording() as Void {
        if (!(Toybox has :ActivityRecording) || activityRunning()) {
            return;
        }
        try {
            createSession();
        } catch (ex) {
            _session = null;
            _lapFields = [];
            _sessionFields = [];
            _strokeFields = [];
        }
    }

    //! The watch is already recording something: creating a second session is a
    //! hard error, so the round runs without being recorded.
    private function activityRunning() as Boolean {
        var info = Activity.getActivityInfo();
        return info != null && info.timerState != null && info.timerState != Activity.TIMER_STATE_OFF;
    }

    private function createSession() as Void {
        var session = ActivityRecording.createSession({:name => "Golf", :sport => Activity.SPORT_GOLF});
        var lap = {:mesgType => FitContributor.MESG_TYPE_LAP};
        var sess = {:mesgType => FitContributor.MESG_TYPE_SESSION};
        _lapFields = [
            session.createField("hole", 0, FitContributor.DATA_TYPE_UINT8, lap),
            session.createField("score", 1, FitContributor.DATA_TYPE_UINT8, lap),
            session.createField("putts", 2, FitContributor.DATA_TYPE_UINT8, lap),
            session.createField("fairway", 3, FitContributor.DATA_TYPE_UINT8, lap),
            session.createField("penalties", 4, FitContributor.DATA_TYPE_UINT8, lap),
            session.createField("strokes_counted", 5, FitContributor.DATA_TYPE_UINT8, lap)
        ];
        // Each counted stroke marks its spot on the track, so shot lengths can be
        // worked out afterwards (round_history.py).
        var record = {:mesgType => FitContributor.MESG_TYPE_RECORD};
        _strokeFields = [
            session.createField("stroke_hole", 20, FitContributor.DATA_TYPE_UINT8, record),
            session.createField("stroke_number", 21, FitContributor.DATA_TYPE_UINT8, record),
            session.createField("stroke_undone", 22, FitContributor.DATA_TYPE_UINT8, record)
        ];
        setStrokeFields(0, 0, 0);
        _sessionFields = [
            session.createField("total_score", 10, FitContributor.DATA_TYPE_UINT16, sess),
            session.createField("total_putts", 11, FitContributor.DATA_TYPE_UINT8, sess),
            session.createField("fairways_hit", 12, FitContributor.DATA_TYPE_UINT8, sess),
            session.createField("greens_in_reg", 13, FitContributor.DATA_TYPE_UINT8, sess)
        ];
        session.start();
        _session = session;
    }
}

//! Closer than this to a hole's tee or green counts as being on it.
const NEAR_HOLE_M = 150;
//! A stroke this close to an unplayed hole's teeing strip is its tee shot.
const STROKE_ADVANCE_M = 40;

function zeros(n as Number) as Array<Number> {
    var out = new [n] as Array<Number>;
    for (var i = 0; i < n; i++) {
        out[i] = 0;
    }
    return out;
}
//! Closer than this to the middle of a course counts as being there.
const AT_COURSE_M = 2000;

//! Green in regulation: on the green with two putts' worth of strokes to spare.
function isGir(par as Number, entry as Array<Number>) as Boolean {
    return entry[SC_STROKES] - entry[SC_PUTTS] <= par - 2;
}

//! Totals over the scored holes.
function totals(pars as Array<Number>, scores as Array<Array<Number>?>) as Dictionary<Symbol, Number> {
    var thru = 0, strokes = 0, par = 0, putts = 0, penalties = 0, fwHit = 0, fwChances = 0, gir = 0;
    for (var i = 0; i < scores.size(); i++) {
        var e = scores[i];
        if (e == null) {
            continue;
        }
        thru += 1;
        strokes += e[SC_STROKES];
        par += pars[i];
        putts += e[SC_PUTTS];
        penalties += e[SC_PENALTIES];
        if (e[SC_FAIRWAY] != FW_NA) {
            fwChances += 1;
            if (e[SC_FAIRWAY] == FW_HIT) {
                fwHit += 1;
            }
        }
        if (isGir(pars[i], e)) {
            gir += 1;
        }
    }
    return {:thru => thru, :strokes => strokes, :par => par, :putts => putts, :penalties => penalties,
            :fwHit => fwHit, :fwChances => fwChances, :gir => gir};
}

//! "+3", "E" or "-1".
function toParString(diff as Number) as String {
    if (diff == 0) {
        return "E";
    }
    return diff > 0 ? "+" + diff : diff.toString();
}
