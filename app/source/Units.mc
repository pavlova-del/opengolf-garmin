import Toybox.Application;
import Toybox.Lang;
import Toybox.Math;
import Toybox.System;

enum {
    UNITS_AUTO = 0,
    UNITS_METRES = 1,
    UNITS_YARDS = 2
}

const METRES_TO_YARDS = 1.0936133d;
const METRES_PER_MILE = 1609.344d;

//! Safely read an application property with a fallback value.
function getProp(key as String, fallback as Object) as Object {
    try {
        var v = Properties.getValue(key);
        if (v != null) {
            return v;
        }
    } catch (ex) {
    }
    return fallback;
}

function getStringProp(key as String) as String {
    var v = $.getProp(key, "");
    if (v instanceof String) {
        return $.trimString(v);
    }
    return "";
}

function isYards() as Boolean {
    var pref = $.getProp("units", UNITS_AUTO);
    if (pref instanceof Number) {
        if (pref == UNITS_METRES) {
            return false;
        }
        if (pref == UNITS_YARDS) {
            return true;
        }
    }
    var settings = System.getDeviceSettings();
    return settings.distanceUnits == System.UNIT_STATUTE;
}

function isAutoAdvanceEnabled() as Boolean {
    var v = $.getProp("autoAdvance", true);
    return v instanceof Boolean ? v : true;
}

//! Convert metres to whole display units (metres or yards).
function toDisplayDist(metres as Number?) as Number? {
    if (metres == null) {
        return null;
    }
    if ($.isYards()) {
        return Math.round(metres * METRES_TO_YARDS).toNumber();
    }
    return metres;
}

function formatDist(metres as Number?) as String {
    var d = $.toDisplayDist(metres);
    if (d == null) {
        return "--";
    }
    return d > 999 ? "999+" : d.toString();
}

function unitShort() as String {
    return $.isYards() ? "yd" : "m";
}

//! Format a coarse distance (e.g. to a nearby golf course).
function formatCoarseDist(metres as Number) as String {
    if ($.isYards()) {
        var tenthsMi = Math.round(metres * 10.0d / METRES_PER_MILE).toNumber();
        if (tenthsMi < 1) {
            return "<0.1 mi";
        }
        return (tenthsMi / 10).toString() + "." + (tenthsMi % 10).toString() + " mi";
    }
    if (metres < 1000) {
        return metres.toString() + " m";
    }
    var tenthsKm = Math.round(metres / 100.0d).toNumber();
    return (tenthsKm / 10).toString() + "." + (tenthsKm % 10).toString() + " km";
}

//! Strip leading and trailing ASCII whitespace.
function trimString(s as String) as String {
    var chars = s.toCharArray();
    var start = 0;
    var end = chars.size() - 1;
    while (start <= end && isSpace(chars[start])) {
        start++;
    }
    while (end >= start && isSpace(chars[end])) {
        end--;
    }
    if (start > end) {
        return "";
    }
    return s.substring(start, end + 1) as String;
}

function isSpace(c as Char) as Boolean {
    return c == ' ' || c == '\t' || c == '\n' || c == '\r';
}
