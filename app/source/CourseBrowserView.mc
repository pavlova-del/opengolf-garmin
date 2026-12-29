import Toybox.Graphics;
import Toybox.Lang;
import Toybox.Position;
import Toybox.WatchUi;

//! Shown on launch when no courses are saved on the watch yet.
class WelcomeView extends WatchUi.View {

    public function initialize() {
        View.initialize();
    }

    public function onShow() as Void {
        UsageCount.check();
    }

    public function onUpdate(dc as Dc) as Void {
        var w = dc.getWidth();
        var h = dc.getHeight();
        var cx = w / 2;
        var vc = Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER;

        dc.setColor(Graphics.COLOR_BLACK, Graphics.COLOR_BLACK);
        dc.clear();

        var q = $.app().lastQuality;
        dc.setColor($.gpsQualityColor(q), Graphics.COLOR_TRANSPARENT);
        dc.fillCircle(cx, (h * 0.06f).toNumber(), (w * 0.02f).toNumber() + 1);

        dc.setColor(Graphics.COLOR_GREEN, Graphics.COLOR_TRANSPARENT);
        dc.drawText(cx, (h * 0.22f).toNumber(), Graphics.FONT_MEDIUM, "OpenGolf", vc);

        var savedCount = CourseStore.listCourses().size();
        var subLine = savedCount == 0
            ? "No course loaded"
            : (savedCount == 1 ? "1 course saved" : savedCount.toString() + " courses saved");
        dc.setColor(Graphics.COLOR_WHITE, Graphics.COLOR_TRANSPARENT);
        dc.drawText(cx, (h * 0.42f).toNumber(), Graphics.FONT_TINY, subLine, vc);

        dc.setColor(Graphics.COLOR_LT_GRAY, Graphics.COLOR_TRANSPARENT);
        var gpsMsg = $.app().lastPos != null ? "GPS ready" : "GPS acquiring...";
        dc.drawText(cx, (h * 0.56f).toNumber(), Graphics.FONT_XTINY, gpsMsg, vc);

        dc.setColor(Graphics.COLOR_WHITE, Graphics.COLOR_TRANSPARENT);
        var actionLine = savedCount == 0 ? "START to load course" : "START for courses";
        dc.drawText(cx, (h * 0.72f).toNumber(), Graphics.FONT_XTINY, actionLine, vc);

        dc.setColor(Graphics.COLOR_DK_GRAY, Graphics.COLOR_TRANSPARENT);
        dc.drawText(cx, (h * 0.87f).toNumber(), Graphics.FONT_XTINY, "OSM worldwide data", vc);
    }
}

class WelcomeDelegate extends WatchUi.BehaviorDelegate {

    public function initialize() {
        BehaviorDelegate.initialize();
    }

    public function onSelect() as Boolean {
        $.showCourseManager(null);
        return true;
    }

    public function onMenu() as Boolean {
        $.showCourseManager(null);
        return true;
    }
}

//! Full-screen progress indicator while searching or downloading a course.
class LoadingView extends WatchUi.View {

    public var title as String;
    public var status as String;

    public function initialize(initialTitle as String, initialStatus as String) {
        View.initialize();
        title = initialTitle;
        status = initialStatus;
    }

    public function setStatus(msg as String) as Void {
        status = msg;
        WatchUi.requestUpdate();
    }

    public function onUpdate(dc as Dc) as Void {
        var w = dc.getWidth();
        var h = dc.getHeight();
        var cx = w / 2;
        var vc = Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER;

        dc.setColor(Graphics.COLOR_BLACK, Graphics.COLOR_BLACK);
        dc.clear();

        dc.setColor(Graphics.COLOR_GREEN, Graphics.COLOR_TRANSPARENT);
        dc.drawText(cx, (h * 0.30f).toNumber(), Graphics.FONT_SMALL, title, vc);

        dc.setColor(Graphics.COLOR_WHITE, Graphics.COLOR_TRANSPARENT);
        dc.drawText(cx, (h * 0.52f).toNumber(), Graphics.FONT_XTINY, status, vc);

        dc.setColor(Graphics.COLOR_DK_GRAY, Graphics.COLOR_TRANSPARENT);
        dc.drawText(cx, (h * 0.82f).toNumber(), Graphics.FONT_XTINY, "BACK to cancel", vc);
    }
}

class LoadingDelegate extends WatchUi.BehaviorDelegate {

    private var _loader as CourseLoader;

    public function initialize(loader as CourseLoader) {
        BehaviorDelegate.initialize();
        _loader = loader;
    }

    public function onBack() as Boolean {
        _loader.cancel();
        WatchUi.popView(WatchUi.SLIDE_DOWN);
        return true;
    }
}

//! Open the unified course picker & worldwide downloader menu.
function showCourseManager(round as Round?) as Void {
    var menu = new WatchUi.Menu2({:title => "Courses"});
    menu.addItem(new WatchUi.MenuItem("Find Nearby", "Uses watch GPS", :nearby, null));

    var query = $.getStringProp("courseQuery");
    var searchSub = query.length() > 0 ? query : "Set in Connect app";
    menu.addItem(new WatchUi.MenuItem("Search Course", searchSub, :search, null));

    var cached = CourseStore.listCourses();
    var currentId = round != null ? round.course.id : CourseStore.getActiveCourseId();
    for (var i = 0; i < cached.size(); i++) {
        var c = cached[i];
        var id = c["id"] as String;
        var name = c["name"] as String;
        var holes = c["holes"] as Number;
        var hasMaps = c["hasMaps"] instanceof Boolean && (c["hasMaps"] as Boolean);
        var sub = holes.toString() + " holes" + (hasMaps ? " - Maps" : "");
        if (currentId != null && id.equals(currentId)) {
            sub = "Active - " + sub;
        }
        menu.addItem(new WatchUi.MenuItem(name, sub, id, null));
    }

    if (cached.size() > 0) {
        var hasUnmapped = false;
        for (var j = 0; j < cached.size(); j++) {
            var hm = cached[j]["hasMaps"];
            if (!(hm instanceof Boolean && (hm as Boolean))) {
                hasUnmapped = true;
                break;
            }
        }
        if (hasUnmapped && $.getStringProp("apiBaseUrl").length() > 0) {
            menu.addItem(new WatchUi.MenuItem("Download Maps", "Upgrade saved course", :upgrade_maps, null));
        }
        menu.addItem(new WatchUi.MenuItem("Delete a Course", cached.size().toString() + " saved", :delete_menu, null));
    }
    if (round == null) {
        menu.addItem(new WatchUi.MenuItem("About", "v" + APP_VERSION, :about, null));
    }

    WatchUi.pushView(menu, new $.CourseManagerDelegate(round), WatchUi.SLIDE_LEFT);
}

class CourseManagerDelegate extends WatchUi.Menu2InputDelegate {

    private var _round as Round?;

    public function initialize(round as Round?) {
        Menu2InputDelegate.initialize();
        _round = round;
    }

    public function onSelect(item as MenuItem) as Void {
        var id = item.getId();
        if (id == :nearby) {
            startNearbySearch();
        } else if (id == :search) {
            startNameSearch();
        } else if (id == :upgrade_maps) {
            showUpgradeMapsMenu();
        } else if (id == :delete_menu) {
            showDeleteMenu();
        } else if (id == :about) {
            var v = new $.AboutView();
            WatchUi.switchToView(v, new $.AboutDelegate(), WatchUi.SLIDE_LEFT);
        } else if (id instanceof String) {
            selectCachedCourse(id);
        }
    }

    private function selectCachedCourse(courseId as String) as Void {
        var round = _round;
        if (round != null) {
            if (courseId.equals(round.course.id)) {
                WatchUi.popView(WatchUi.SLIDE_RIGHT);
                return;
            }
            if (!round.isEmpty()) {
                WatchUi.popView(WatchUi.SLIDE_RIGHT);
                $.toast("Finish this round first");
                return;
            }
            var nextCourse = CourseStore.loadCourse(courseId);
            if (nextCourse != null) {
                round.switchCourse(nextCourse);
                WatchUi.popView(WatchUi.SLIDE_RIGHT);
                $.toast(nextCourse.label());
            } else {
                $.toast("Course load error");
            }
            return;
        }
        var loaded = CourseStore.loadCourse(courseId);
        if (loaded != null) {
            WatchUi.popView(WatchUi.SLIDE_DOWN);
            $.app().openCourse(loaded);
        } else {
            $.toast("Course load error");
        }
    }

    private function startNearbySearch() as Void {
        var round = _round;
        var pos = round != null && round.pos != null ? round.pos : $.app().lastPos;
        if (pos == null) {
            pos = $.readWatchFallbackPos();
        }
        if (pos == null) {
            $.toast("Step outside for GPS, or use Search");
            return;
        }
        var latDeg = pos[0] * 57.29577951308232d;
        var lonDeg = pos[1] * 57.29577951308232d;
        var flow = new $.CourseDownloadFlow(_round);
        flow.runNearby(latDeg, lonDeg);
    }

    private function startNameSearch() as Void {
        var query = $.getStringProp("courseQuery");
        if (query.length() == 0) {
            $.toast("Set Course Search in Connect app");
            return;
        }
        var flow = new $.CourseDownloadFlow(_round);
        flow.runSearch(query);
    }

    private function showUpgradeMapsMenu() as Void {
        var cached = CourseStore.listCourses();
        var menu = new WatchUi.Menu2({:title => "Download Maps"});
        var count = 0;
        for (var i = 0; i < cached.size(); i++) {
            var c = cached[i];
            var hm = c["hasMaps"];
            if (hm instanceof Boolean && (hm as Boolean)) {
                continue;
            }
            menu.addItem(new WatchUi.MenuItem(c["name"] as String, (c["holes"] as Number).toString() + " holes", c["id"] as String, null));
            count++;
        }
        if (count == 0) {
            $.toast("All courses have maps");
            return;
        }
        WatchUi.switchToView(menu, new $.UpgradeMapsDelegate(_round), WatchUi.SLIDE_LEFT);
    }

    private function showDeleteMenu() as Void {
        var cached = CourseStore.listCourses();
        var menu = new WatchUi.Menu2({:title => "Delete Course"});
        var activeId = _round != null ? _round.course.id : null;
        for (var i = 0; i < cached.size(); i++) {
            var c = cached[i];
            var cid = c["id"] as String;
            if (activeId != null && cid.equals(activeId)) {
                continue;
            }
            menu.addItem(new WatchUi.MenuItem(c["name"] as String, (c["holes"] as Number).toString() + " holes", cid, null));
        }
        if (cached.size() == 1 && activeId != null) {
            $.toast("Can't delete active course");
            return;
        }
        WatchUi.switchToView(menu, new $.DeleteCourseDelegate(), WatchUi.SLIDE_LEFT);
    }
}

class UpgradeMapsDelegate extends WatchUi.Menu2InputDelegate {

    private var _round as Round?;

    public function initialize(round as Round?) {
        Menu2InputDelegate.initialize();
        _round = round;
    }

    public function onSelect(item as MenuItem) as Void {
        var id = item.getId();
        if (id instanceof String) {
            var entry = CourseStore.findEntry(id);
            var name = entry != null && entry["name"] instanceof String ? (entry["name"] as String) : "Course";
            var flow = new $.CourseDownloadFlow(_round);
            flow.startDownload({"id" => id, "name" => name});
        }
    }
}

class DeleteCourseDelegate extends WatchUi.Menu2InputDelegate {

    public function initialize() {
        Menu2InputDelegate.initialize();
    }

    public function onSelect(item as MenuItem) as Void {
        var id = item.getId();
        if (id instanceof String) {
            CourseStore.deleteCourse(id);
            $.toast("Course deleted");
        }
        WatchUi.popView(WatchUi.SLIDE_RIGHT);
    }
}

//! Orchestrates LoadingView -> SearchResults menu -> Course download -> Open round.
class CourseDownloadFlow {

    private var _round as Round?;
    private var _loader as CourseLoader;
    private var _loadingView as LoadingView?;

    public function initialize(round as Round?) {
        _round = round;
        _loader = new $.CourseLoader();
    }

    public function runNearby(latDeg as Double, lonDeg as Double) as Void {
        var view = new $.LoadingView("Nearby Courses", "Searching...");
        _loadingView = view;
        WatchUi.switchToView(view, new $.LoadingDelegate(_loader), WatchUi.SLIDE_LEFT);
        _loader.findNearby(latDeg, lonDeg, method(:onProgress), method(:onListComplete));
    }

    public function runSearch(query as String) as Void {
        var view = new $.LoadingView("Course Search", "Searching...");
        _loadingView = view;
        WatchUi.switchToView(view, new $.LoadingDelegate(_loader), WatchUi.SLIDE_LEFT);
        _loader.searchByName(query, method(:onProgress), method(:onListComplete));
    }

    public function startDownload(item as Dictionary) as Void {
        var view = new $.LoadingView("Downloading", item["name"] as String);
        _loadingView = view;
        WatchUi.switchToView(view, new $.LoadingDelegate(_loader), WatchUi.SLIDE_LEFT);
        var protectId = _round != null ? _round.course.id : null;
        _loader.downloadCourse(item, protectId, method(:onProgress), method(:onDownloadComplete));
    }

    public function onProgress(msg as String) as Void {
        var v = _loadingView;
        if (v != null) {
            v.setStatus(msg);
        }
    }

    public function onListComplete(courses as Array<Dictionary>?, err as String?) as Void {
        if (err != null) {
            WatchUi.popView(WatchUi.SLIDE_RIGHT);
            $.toast(err);
            return;
        }
        if (courses == null || courses.size() == 0) {
            WatchUi.popView(WatchUi.SLIDE_RIGHT);
            $.toast("No golf courses found");
            return;
        }
        var menu = new WatchUi.Menu2({:title => "Select Course"});
        var limit = courses.size() > 20 ? 20 : courses.size();
        for (var i = 0; i < limit; i++) {
            var c = courses[i];
            var name = c["name"] as String;
            var sub = "";
            var dist = c["dist"];
            var area = c["area"];
            if (dist instanceof Number) {
                sub = $.formatCoarseDist(dist);
            } else if (area instanceof String) {
                sub = area;
            }
            menu.addItem(new WatchUi.MenuItem(name, sub, i, null));
        }
        WatchUi.switchToView(menu, new $.SearchResultsDelegate(self, courses), WatchUi.SLIDE_LEFT);
    }

    public function onDownloadComplete(course as Course?, err as String?) as Void {
        if (err != null || course == null) {
            WatchUi.popView(WatchUi.SLIDE_RIGHT);
            $.toast(err != null ? err : "Download failed");
            return;
        }
        var round = _round;
        if (round != null) {
            if (course.id.equals(round.course.id)) {
                round.refreshCourse(course);
                WatchUi.popView(WatchUi.SLIDE_RIGHT);
                $.toast(course.hasMaps ? "Maps updated" : course.label());
                return;
            }
            if (!round.isEmpty()) {
                WatchUi.popView(WatchUi.SLIDE_RIGHT);
                $.toast("Saved: " + course.label());
                return;
            }
            round.switchCourse(course);
            WatchUi.popView(WatchUi.SLIDE_RIGHT);
            $.toast(course.label());
            return;
        }
        WatchUi.popView(WatchUi.SLIDE_DOWN);
        $.app().openCourse(course);
    }
}

class SearchResultsDelegate extends WatchUi.Menu2InputDelegate {

    private var _flow as CourseDownloadFlow;
    private var _courses as Array<Dictionary>;

    public function initialize(flow as CourseDownloadFlow, courses as Array<Dictionary>) {
        Menu2InputDelegate.initialize();
        _flow = flow;
        _courses = courses;
    }

    public function onSelect(item as MenuItem) as Void {
        var idx = item.getId() as Number;
        if (idx >= 0 && idx < _courses.size()) {
            _flow.startDownload(_courses[idx]);
        }
    }
}

//! Version, settings summary, and required OpenStreetMap ODbL attribution.
class AboutView extends WatchUi.View {

    public function initialize() {
        View.initialize();
    }

    public function onUpdate(dc as Dc) as Void {
        var w = dc.getWidth();
        var h = dc.getHeight();
        var cx = w / 2;
        var vc = Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER;

        dc.setColor(Graphics.COLOR_BLACK, Graphics.COLOR_BLACK);
        dc.clear();

        dc.setColor(Graphics.COLOR_GREEN, Graphics.COLOR_TRANSPARENT);
        dc.drawText(cx, (h * 0.16f).toNumber(), Graphics.FONT_SMALL, "OpenGolf v" + APP_VERSION, vc);

        var cached = CourseStore.listCourses().size();
        var mode = $.getStringProp("apiBaseUrl").length() > 0 ? "Map Server + OSM" : "Direct OSM";
        dc.setColor(Graphics.COLOR_WHITE, Graphics.COLOR_TRANSPARENT);
        dc.drawText(cx, (h * 0.34f).toNumber(), Graphics.FONT_XTINY, "Units: " + ($.isYards() ? "Yards" : "Metres"), vc);
        dc.drawText(cx, (h * 0.46f).toNumber(), Graphics.FONT_XTINY, "Saved: " + cached + "/" + MAX_CACHED_COURSES + " courses", vc);
        dc.drawText(cx, (h * 0.58f).toNumber(), Graphics.FONT_XTINY, "Mode: " + mode, vc);

        dc.setColor(Graphics.COLOR_LT_GRAY, Graphics.COLOR_TRANSPARENT);
        dc.drawText(cx, (h * 0.74f).toNumber(), Graphics.FONT_XTINY, "Data (c) OpenStreetMap", vc);
        dc.drawText(cx, (h * 0.84f).toNumber(), Graphics.FONT_XTINY, "contributors (ODbL)", vc);
    }
}

class AboutDelegate extends WatchUi.BehaviorDelegate {

    public function initialize() {
        BehaviorDelegate.initialize();
    }

    public function onBack() as Boolean {
        WatchUi.popView(WatchUi.SLIDE_RIGHT);
        return true;
    }

    public function onSelect() as Boolean {
        WatchUi.popView(WatchUi.SLIDE_RIGHT);
        return true;
    }
}
