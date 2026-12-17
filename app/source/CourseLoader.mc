import Toybox.Communications;
import Toybox.Lang;
import Toybox.Math;

//! Hybrid worldwide golf course loader:
//!   1. When apiBaseUrl is configured, queries the OpenGolf Course API server
//!      for full hole maps (rough, fairways, bunkers, water, greens, approach zoom)
//!      and falls back automatically to OpenStreetMap if unreachable.
//!   2. When apiBaseUrl is blank (or unreachable), queries OpenStreetMap Overpass
//!      & Nominatim directly with compact ~10 KB payloads safe for watch RAM.
class CourseLoader {

    private const OVERPASS_MIRRORS = [
        "https://maps.mail.ru/osm/tools/overpass/api/interpreter",
        "https://overpass-api.de/api/interpreter",
        "https://overpass.kumi.systems/api/interpreter"
    ];
    private const NOMINATIM_URL = "https://nominatim.openstreetmap.org/search";

    private var _cancelled as Boolean = false;
    private var _onProgress as Method?;
    private var _onListDone as Method?;
    private var _onCourseDone as Method?;

    // Active request state
    private var _latDeg as Double = 0.0d;
    private var _lonDeg as Double = 0.0d;
    private var _query as String = "";
    private var _mirrorIdx as Number = 0;
    private var _selectedItem as Dictionary?;
    private var _protectId as String?;
    private var _downloadSlot as Number = -1;
    private var _downloadCourseId as String = "";
    private var _downloadHoleNums as Array<Number> = [];
    private var _downloadHoleIdx as Number = 0;
    private var _mapsDownloaded as Number = 0;

    public function initialize() {
    }

    public function cancel() as Void {
        _cancelled = true;
        Communications.cancelAllRequests();
    }

    //! Configured OpenGolf Course API base URL (no trailing slash), or "" if unset.
    public function apiBaseUrl() as String {
        var url = $.getStringProp("apiBaseUrl");
        while (url.length() > 0 && "/".equals(url.substring(url.length() - 1, url.length()))) {
            url = url.substring(0, url.length() - 1) as String;
        }
        return url;
    }

    //! Find golf courses near (latDeg, lonDeg).
    public function findNearby(latDeg as Double, lonDeg as Double, onProgress as Method, onDone as Method) as Void {
        _cancelled = false;
        _latDeg = latDeg;
        _lonDeg = lonDeg;
        _onProgress = onProgress;
        _onListDone = onDone;
        _mirrorIdx = 0;

        var api = apiBaseUrl();
        if (api.length() > 0) {
            reportProgress("Searching nearby...");
            Communications.makeWebRequest(
                api + "/v1/nearby",
                {"lat" => latDeg.format("%.5f"), "lon" => lonDeg.format("%.5f"), "radius" => "50000"},
                jsonGetOptions(),
                method(:onApiNearby)
            );
        } else {
            fetchOverpassNearby();
        }
    }

    //! Search worldwide golf courses by name.
    public function searchByName(query as String, onProgress as Method, onDone as Method) as Void {
        _cancelled = false;
        _query = $.trimString(query);
        _onProgress = onProgress;
        _onListDone = onDone;

        if (_query.length() == 0) {
            finishList(null, "Set a course name in Garmin Connect settings");
            return;
        }

        var api = apiBaseUrl();
        if (api.length() > 0) {
            reportProgress("Searching: " + _query);
            Communications.makeWebRequest(
                api + "/v1/search",
                {"q" => _query},
                jsonGetOptions(),
                method(:onApiSearch)
            );
        } else {
            fetchNominatimSearch();
        }
    }

    //! Download a course chosen from findNearby or searchByName, and save it to CourseStore.
    public function downloadCourse(item as Dictionary, protectCourseId as String?, onProgress as Method, onDone as Method) as Void {
        _cancelled = false;
        _selectedItem = item;
        _protectId = protectCourseId;
        _onProgress = onProgress;
        _onCourseDone = onDone;
        _mirrorIdx = 0;

        var api = apiBaseUrl();
        var id = item["id"] as String;
        if (api.length() > 0) {
            reportProgress("Loading course...");
            Communications.makeWebRequest(
                api + "/v1/course",
                {"id" => id},
                jsonGetOptions(),
                method(:onApiCourse)
            );
        } else {
            startOverpassDownload();
        }
    }

    // --------------------------------------------------------- API Handlers --

    public function onApiNearby(code as Number, data as Dictionary or String or Null) as Void {
        if (_cancelled) {
            return;
        }
        if (code == 200 && data instanceof Dictionary) {
            var courses = data["courses"];
            if (courses instanceof Array) {
                finishList(courses as Array<Dictionary>, null);
                return;
            }
        }
        // Automatic fallback to OpenStreetMap Overpass.
        _mirrorIdx = 0;
        fetchOverpassNearby();
    }

    public function onApiSearch(code as Number, data as Dictionary or String or Null) as Void {
        if (_cancelled) {
            return;
        }
        if (code == 200 && data instanceof Dictionary) {
            var courses = data["courses"];
            if (courses instanceof Array) {
                finishList(courses as Array<Dictionary>, null);
                return;
            }
        }
        fetchNominatimSearch();
    }

    public function onApiCourse(code as Number, data as Dictionary or String or Null) as Void {
        if (_cancelled) {
            return;
        }
        if (code == 200 && data instanceof Dictionary) {
            var holes = data["holes"];
            if (holes instanceof Array && holes.size() > 0) {
                var item = _selectedItem as Dictionary;
                if (!data.hasKey("id")) {
                    data["id"] = item["id"];
                }
                if (!data.hasKey("name")) {
                    data["name"] = item["name"];
                }
                // Read hasMaps BEFORE saveCourse(), which overwrites data["hasMaps"] = false
                // until per-hole vector maps finish downloading.
                var wantMaps = data["hasMaps"] instanceof Boolean && (data["hasMaps"] as Boolean);
                var entry = CourseStore.saveCourse(data, false, _protectId);
                _downloadSlot = entry["slot"] as Number;
                _downloadCourseId = entry["id"] as String;
                if (wantMaps) {
                    _downloadHoleNums = new [holes.size()] as Array<Number>;
                    for (var i = 0; i < holes.size(); i++) {
                        var h = holes[i] as Dictionary;
                        var n = h["n"];
                        _downloadHoleNums[i] = n instanceof Number ? n : (i + 1);
                    }
                    _downloadHoleIdx = 0;
                    _mapsDownloaded = 0;
                    fetchNextHoleMap();
                } else {
                    finishCourse(CourseStore.loadCourse(_downloadCourseId), null);
                }
                return;
            }
        }
        // Server explicitly confirmed the course has no mapped holes/greens on OSM;
        // stop immediately instead of wasting time retrying Overpass mirrors.
        if (code == 404) {
            finishCourse(null, "Not mapped on OSM");
            return;
        }
        // Fallback to direct Overpass download when our API server is unreachable/busy.
        _mirrorIdx = 0;
        startOverpassDownload();
    }

    private function fetchNextHoleMap() as Void {
        if (_cancelled) {
            return;
        }
        if (_downloadHoleIdx >= _downloadHoleNums.size()) {
            if (_mapsDownloaded > 0) {
                CourseStore.setCourseHasMaps(_downloadCourseId, true);
            }
            finishCourse(CourseStore.loadCourse(_downloadCourseId), null);
            return;
        }
        var total = _downloadHoleNums.size();
        var n = _downloadHoleNums[_downloadHoleIdx];
        reportProgress("Hole maps " + (_downloadHoleIdx + 1) + "/" + total);
        Communications.makeWebRequest(
            apiBaseUrl() + "/v1/hole",
            {"id" => _downloadCourseId, "n" => n.toString()},
            jsonGetOptions(),
            method(:onApiHoleMap)
        );
    }

    public function onApiHoleMap(code as Number, data as Dictionary or String or Null) as Void {
        if (_cancelled) {
            return;
        }
        if (code == 200 && data instanceof Dictionary && data.hasKey("views")) {
            CourseStore.saveHoleMap(_downloadSlot, _downloadHoleIdx, data);
            _mapsDownloaded++;
        }
        _downloadHoleIdx++;
        fetchNextHoleMap();
    }

    // ---------------------------------------------------- Overpass Fallback --

    private function fetchOverpassNearby() as Void {
        if (_cancelled) {
            return;
        }
        if (_mirrorIdx >= OVERPASS_MIRRORS.size()) {
            finishList(null, "Network busy - check phone connection");
            return;
        }
        reportProgress(_mirrorIdx == 0 ? "Finding courses..." : "Retrying server " + (_mirrorIdx + 1) + "...");
        var latStr = _latDeg.format("%.5f");
        var lonStr = _lonDeg.format("%.5f");
        var q = "[out:json][timeout:15];"
            + "(way[\"leisure\"=\"golf_course\"](around:50000," + latStr + "," + lonStr + ");"
            + "relation[\"leisure\"=\"golf_course\"](around:50000," + latStr + "," + lonStr + "););"
            + "out tags bb 25;";
        Communications.makeWebRequest(
            OVERPASS_MIRRORS[_mirrorIdx],
            {"data" => q},
            jsonGetOptions(),
            method(:onOverpassNearby)
        );
    }

    public function onOverpassNearby(code as Number, data as Dictionary or String or Null) as Void {
        if (_cancelled) {
            return;
        }
        if (code == 200 && data instanceof Dictionary) {
            var items = OverpassParser.parseNearby(data, _latDeg, _lonDeg);
            finishList(items, null);
            return;
        }
        _mirrorIdx++;
        fetchOverpassNearby();
    }

    private function fetchNominatimSearch() as Void {
        if (_cancelled) {
            return;
        }
        reportProgress("Searching OSM...");
        var q = _query;
        if (q.toLower().find("golf") == null) {
            q = q + " golf";
        }
        Communications.makeWebRequest(
            NOMINATIM_URL,
            {"q" => q, "format" => "geojson", "limit" => "10"},
            jsonGetOptions(),
            method(:onNominatimSearch)
        );
    }

    public function onNominatimSearch(code as Number, data as Dictionary or String or Null) as Void {
        if (_cancelled) {
            return;
        }
        if (code == 200 && data instanceof Dictionary) {
            var items = OverpassParser.parseNominatim(data);
            finishList(items, null);
            return;
        }
        finishList(null, httpErrorText(code));
    }

    private function startOverpassDownload() as Void {
        if (_cancelled) {
            return;
        }
        var item = _selectedItem as Dictionary;
        var bbox = item["bbox"];
        if (bbox instanceof Array && bbox.size() >= 4) {
            fetchOverpassCourse(bbox as Array<Double>);
        } else {
            // Need bounding box for this OSM ID first.
            fetchOverpassBbox(item["id"] as String);
        }
    }

    private function fetchOverpassBbox(osmId as String) as Void {
        if (_mirrorIdx >= OVERPASS_MIRRORS.size()) {
            finishCourse(null, "Could not fetch course bounds");
            return;
        }
        var slash = osmId.find("/");
        if (slash == null) {
            finishCourse(null, "Invalid course ID");
            return;
        }
        var typ = osmId.substring(0, slash) as String;
        var num = osmId.substring(slash + 1, osmId.length()) as String;
        reportProgress("Locating course...");
        var q = "[out:json][timeout:15];" + typ + "(" + num + ");out tags bb;";
        Communications.makeWebRequest(
            OVERPASS_MIRRORS[_mirrorIdx],
            {"data" => q},
            jsonGetOptions(),
            method(:onOverpassBbox)
        );
    }

    public function onOverpassBbox(code as Number, data as Dictionary or String or Null) as Void {
        if (_cancelled) {
            return;
        }
        if (code == 200 && data instanceof Dictionary) {
            var els = data["elements"];
            if (els instanceof Array && els.size() > 0 && els[0] instanceof Dictionary) {
                var bbox = OverpassParser.extractBounds(els[0] as Dictionary);
                if (bbox != null) {
                    (_selectedItem as Dictionary)["bbox"] = bbox;
                    _mirrorIdx = 0;
                    fetchOverpassCourse(bbox);
                    return;
                }
            }
        }
        _mirrorIdx++;
        fetchOverpassBbox((_selectedItem as Dictionary)["id"] as String);
    }

    private function fetchOverpassCourse(bbox as Array<Double>) as Void {
        if (_cancelled) {
            return;
        }
        if (_mirrorIdx >= OVERPASS_MIRRORS.size()) {
            finishCourse(null, "Download failed - try again");
            return;
        }
        reportProgress(_mirrorIdx == 0 ? "Downloading holes..." : "Retrying server " + (_mirrorIdx + 1) + "...");
        var pad = OverpassParser.padBbox(bbox);
        var boxStr = pad[0].format("%.5f") + "," + pad[1].format("%.5f") + ","
            + pad[2].format("%.5f") + "," + pad[3].format("%.5f");
        var q = "[out:json][timeout:20];"
            + "way[\"golf\"=\"hole\"](" + boxStr + ");out tags geom;"
            + "(way[\"golf\"=\"green\"](" + boxStr + ");relation[\"golf\"=\"green\"](" + boxStr + "););out tags bb;";
        Communications.makeWebRequest(
            OVERPASS_MIRRORS[_mirrorIdx],
            {"data" => q},
            jsonGetOptions(),
            method(:onOverpassCourse)
        );
    }

    public function onOverpassCourse(code as Number, data as Dictionary or String or Null) as Void {
        if (_cancelled) {
            return;
        }
        if (code == 200 && data instanceof Dictionary) {
            var item = _selectedItem as Dictionary;
            var id = item["id"] as String;
            var name = item["name"] as String;
            var parsed = OverpassParser.parseCourse(id, name, data);
            if (parsed == null) {
                finishCourse(null, "Course holes not mapped on OSM");
                return;
            }
            CourseStore.saveCourse(parsed, false, _protectId);
            finishCourse(CourseStore.loadCourse(id), null);
            return;
        }
        _mirrorIdx++;
        var item = _selectedItem as Dictionary;
        fetchOverpassCourse(item["bbox"] as Array<Double>);
    }

    // -------------------------------------------------------------- Helpers --

    private function jsonGetOptions() as {:method as Communications.HttpRequestMethod, :headers as Dictionary, :responseType as Communications.HttpResponseContentType} {
        return {
            :method => Communications.HTTP_REQUEST_METHOD_GET,
            :headers => {
                "Accept" => "application/json",
                "User-Agent" => "OpenGolf-Garmin-CIQ/" + APP_VERSION
            },
            :responseType => Communications.HTTP_RESPONSE_CONTENT_TYPE_JSON
        };
    }

    private function reportProgress(msg as String) as Void {
        var cb = _onProgress;
        if (cb != null) {
            cb.invoke(msg);
        }
    }

    private function finishList(courses as Array<Dictionary>?, err as String?) as Void {
        var cb = _onListDone;
        _onListDone = null;
        if (cb != null) {
            cb.invoke(courses, err);
        }
    }

    private function finishCourse(course as Course?, err as String?) as Void {
        var cb = _onCourseDone;
        _onCourseDone = null;
        if (cb != null) {
            cb.invoke(course, err);
        }
    }

    private function httpErrorText(code as Number) as String {
        if (code == Communications.BLE_CONNECTION_UNAVAILABLE || code == -104) {
            return "Phone not connected";
        }
        if (code == Communications.NETWORK_RESPONSE_OUT_OF_MEMORY || code == -403) {
            return "Course data too large";
        }
        if (code == Communications.NETWORK_REQUEST_TIMED_OUT || code == -300) {
            return "Request timed out";
        }
        return "Network error (" + code + ")";
    }
}
