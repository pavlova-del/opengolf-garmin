import Toybox.Application;
import Toybox.Lang;
import Toybox.Math;

const MAX_CACHED_COURSES = 5;
const MAX_STORED_HOLES = 27;

//! Persistent on-watch cache for downloaded golf courses and per-hole maps.
//! Uses fixed slots (0..MAX_CACHED_COURSES-1) so each hole map sits under its own
//! small Storage key and deleting or evicting a course never orphans data.
module CourseStore {

    const KEY_INDEX = "cs_index";
    const KEY_ACTIVE = "activeCourseId";

    function courseKey(slot as Number) as String {
        return "cs_c_" + slot;
    }

    function mapKey(slot as Number, holeIdx as Number) as String {
        return "cs_m_" + slot + "_" + holeIdx;
    }

    //! Cached course summaries, most recently used first.
    function listCourses() as Array<Dictionary> {
        var raw = Storage.getValue(KEY_INDEX);
        if (raw instanceof Array) {
            return raw as Array<Dictionary>;
        }
        return [] as Array<Dictionary>;
    }

    function findEntry(courseId as String) as Dictionary? {
        var list = listCourses();
        for (var i = 0; i < list.size(); i++) {
            var e = list[i];
            if (courseId.equals(e["id"] as Object?)) {
                return e;
            }
        }
        return null;
    }

    function getActiveCourseId() as String? {
        var v = Storage.getValue(KEY_ACTIVE);
        return v instanceof String ? v : null;
    }

    function setActiveCourseId(courseId as String) as Void {
        Storage.setValue(KEY_ACTIVE, courseId);
    }

    function loadCourse(courseId as String) as Course? {
        var entry = findEntry(courseId);
        if (entry == null) {
            return null;
        }
        var slot = entry["slot"];
        if (!(slot instanceof Number)) {
            return null;
        }
        var data = Storage.getValue(courseKey(slot));
        if (!(data instanceof Dictionary)) {
            return null;
        }
        var holes = data["holes"];
        if (!(holes instanceof Array) || holes.size() == 0) {
            return null;
        }
        return new $.Course(data as Dictionary, slot);
    }

    function loadActiveOrFirstCourse() as Course? {
        var active = getActiveCourseId();
        if (active != null) {
            var c = loadCourse(active);
            if (c != null) {
                return c;
            }
        }
        var list = listCourses();
        for (var i = 0; i < list.size(); i++) {
            var id = list[i]["id"];
            if (id instanceof String) {
                var c = loadCourse(id);
                if (c != null) {
                    setActiveCourseId(id);
                    return c;
                }
            }
        }
        return null;
    }

    function loadHoleMapData(slot as Number, holeIdx as Number) as Dictionary? {
        if (slot < 0 || holeIdx < 0) {
            return null;
        }
        var data = Storage.getValue(mapKey(slot, holeIdx));
        return data instanceof Dictionary ? (data as Dictionary) : null;
    }

    function saveHoleMap(slot as Number, holeIdx as Number, mapData as Dictionary) as Void {
        if (slot < 0 || holeIdx < 0 || holeIdx >= MAX_STORED_HOLES) {
            return;
        }
        Storage.setValue(mapKey(slot, holeIdx), mapData as Application.Storage.ValueType);
    }

    //! Store a downloaded course and return its index entry (including its storage slot).
    //! If the cache is full, evicts the oldest course other than `protectCourseId`.
    function saveCourse(courseData as Dictionary, hasMaps as Boolean, protectCourseId as String?) as Dictionary {
        var id = courseData["id"] as String;
        var name = courseData["name"] as String;
        var holes = courseData["holes"] as Array<Dictionary>;
        var list = listCourses();

        var existingIdx = -1;
        var slot = -1;
        for (var i = 0; i < list.size(); i++) {
            if (id.equals(list[i]["id"] as Object?)) {
                existingIdx = i;
                slot = list[i]["slot"] as Number;
                break;
            }
        }

        if (existingIdx >= 0) {
            clearSlotMaps(slot);
            list = removeAt(list, existingIdx);
        } else {
            slot = findFreeSlot(list);
            if (slot < 0) {
                // Evict least-recently-used course that isn't protected.
                var evictIdx = list.size() - 1;
                while (evictIdx > 0 && protectCourseId != null && protectCourseId.equals(list[evictIdx]["id"] as Object?)) {
                    evictIdx--;
                }
                slot = list[evictIdx]["slot"] as Number;
                clearSlot(slot);
                list = removeAt(list, evictIdx);
            }
        }

        courseData["hasMaps"] = hasMaps;
        Storage.setValue(courseKey(slot), courseData as Application.Storage.ValueType);

        var centre = computeCentre(holes);
        var entry = {
            "id" => id,
            "name" => name,
            "holes" => holes.size(),
            "lat" => centre[0],
            "lon" => centre[1],
            "hasMaps" => hasMaps,
            "slot" => slot
        } as Dictionary;

        // Place most-recently-saved course at the front.
        var updated = new [list.size() + 1] as Array<Dictionary>;
        updated[0] = entry;
        for (var i = 0; i < list.size(); i++) {
            updated[i + 1] = list[i];
        }
        Storage.setValue(KEY_INDEX, updated as Array<Application.Storage.ValueType>);
        setActiveCourseId(id);
        return entry;
    }

    function setCourseHasMaps(courseId as String, hasMaps as Boolean) as Void {
        var list = listCourses();
        var changed = false;
        for (var i = 0; i < list.size(); i++) {
            if (courseId.equals(list[i]["id"] as Object?)) {
                list[i]["hasMaps"] = hasMaps;
                var slot = list[i]["slot"] as Number;
                var data = Storage.getValue(courseKey(slot));
                if (data instanceof Dictionary) {
                    data["hasMaps"] = hasMaps;
                    Storage.setValue(courseKey(slot), data as Application.Storage.ValueType);
                }
                changed = true;
                break;
            }
        }
        if (changed) {
            Storage.setValue(KEY_INDEX, list as Array<Application.Storage.ValueType>);
        }
    }

    function deleteCourse(courseId as String) as Boolean {
        var list = listCourses();
        for (var i = 0; i < list.size(); i++) {
            if (courseId.equals(list[i]["id"] as Object?)) {
                var slot = list[i]["slot"] as Number;
                clearSlot(slot);
                list = removeAt(list, i);
                Storage.setValue(KEY_INDEX, list as Array<Application.Storage.ValueType>);
                if (courseId.equals(getActiveCourseId())) {
                    if (list.size() > 0) {
                        setActiveCourseId(list[0]["id"] as String);
                    } else {
                        Storage.deleteValue(KEY_ACTIVE);
                    }
                }
                return true;
            }
        }
        return false;
    }

    //! Nearest cached course within maxMetres of `pos`, or null.
    function findNearestCached(pos as Array<Double>, maxMetres as Number) as Dictionary? {
        var list = listCourses();
        var best = null;
        var bestDist = maxMetres + 1;
        for (var i = 0; i < list.size(); i++) {
            var e = list[i];
            var lat = e["lat"];
            var lon = e["lon"];
            if (lat instanceof Number && lon instanceof Number) {
                var d = $.distanceTo(pos, [lat, lon]);
                if (d != null && d < bestDist) {
                    bestDist = d;
                    best = e;
                }
            }
        }
        return best;
    }

    function clearAll() as Void {
        var list = listCourses();
        for (var i = 0; i < list.size(); i++) {
            var slot = list[i]["slot"];
            if (slot instanceof Number) {
                clearSlot(slot);
            }
        }
        Storage.deleteValue(KEY_INDEX);
        Storage.deleteValue(KEY_ACTIVE);
    }

    function clearSlot(slot as Number) as Void {
        Storage.deleteValue(courseKey(slot));
        clearSlotMaps(slot);
    }

    function clearSlotMaps(slot as Number) as Void {
        for (var h = 0; h < MAX_STORED_HOLES; h++) {
            Storage.deleteValue(mapKey(slot, h));
        }
    }

    function findFreeSlot(list as Array<Dictionary>) as Number {
        for (var s = 0; s < MAX_CACHED_COURSES; s++) {
            var used = false;
            for (var i = 0; i < list.size(); i++) {
                if (s == list[i]["slot"]) {
                    used = true;
                    break;
                }
            }
            if (!used) {
                return s;
            }
        }
        return -1;
    }

    function removeAt(list as Array<Dictionary>, idx as Number) as Array<Dictionary> {
        var out = new [list.size() - 1] as Array<Dictionary>;
        var k = 0;
        for (var i = 0; i < list.size(); i++) {
            if (i != idx) {
                out[k] = list[i];
                k++;
            }
        }
        return out;
    }

    function computeCentre(holes as Array<Dictionary>) as Array<Number> {
        var sumLat = 0.0d;
        var sumLon = 0.0d;
        var n = 0;
        for (var i = 0; i < holes.size(); i++) {
            var h = holes[i];
            var pt = h["m"];
            if (!(pt instanceof Array)) {
                pt = h["tee"];
            }
            if (pt instanceof Array && pt.size() >= 2) {
                sumLat += (pt[0] as Number).toDouble();
                sumLon += (pt[1] as Number).toDouble();
                n++;
            }
        }
        if (n == 0) {
            return [0, 0];
        }
        return [Math.round(sumLat / n).toNumber(), Math.round(sumLon / n).toNumber()];
    }
}
