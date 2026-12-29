import Toybox.Application;
import Toybox.Communications;
import Toybox.Cryptography;
import Toybox.Lang;
import Toybox.System;
import Toybox.Time;

(:release)
const COUNT_USERS as Boolean = true;
//! Debug and test builds send nothing, so testing never adds to the real count.
(:debug)
const COUNT_USERS as Boolean = false;

//! Anonymous user count: tells the map server once a day that the app was opened on this watch.
//! Sends a random ID made up here, the app version and the watch model, and nothing else.
//! No map server set, or switched off in settings: nothing sent.
module UsageCount {

    const APP_KEY = "og";
    const ID_KEY = "usage_id";
    const DAY_KEY = "usage_day";
    const RETRY_MS = 60000;

    var _lastTryMs as Number?;

    //! Days are UTC, to match the server's.
    function today() as Number {
        return Time.now().value() / 86400;
    }

    //! This watch's random ID (16 hex characters), made on first use.
    function userId() as String {
        var saved = Storage.getValue(ID_KEY);
        if (saved instanceof String) {
            return saved;
        }
        var bytes = Cryptography.randomBytes(8);
        var id = "";
        for (var i = 0; i < bytes.size(); i++) {
            id += (bytes[i] & 0xFF).format("%02x");
        }
        Storage.setValue(ID_KEY, id);
        return id;
    }

    function isEnabled() as Boolean {
        var v = $.getProp("usageCount", true);
        return !(v instanceof Boolean) || v;
    }

    //! True when switched on, the phone is connected, today isn't counted yet, and the last try
    //! was over a minute ago (the server can take that long to wake up).
    function isDue(enabled as Boolean, phoneConnected as Boolean, day as Number, nowMs as Number) as Boolean {
        if (!enabled || !phoneConnected) {
            return false;
        }
        var sent = Storage.getValue(DAY_KEY);
        if (sent instanceof Number && sent == day) {
            return false;
        }
        var last = _lastTryMs;
        return last == null || (nowMs - last).abs() >= RETRY_MS;
    }

    function markSent(day as Number) as Void {
        Storage.setValue(DAY_KEY, day);
    }

    function params() as Dictionary<Object, Object> {
        return {
            "app" => APP_KEY,
            "id" => userId(),
            "v" => APP_VERSION,
            "m" => System.getDeviceSettings().partNumber
        } as Dictionary<Object, Object>;
    }

    //! Called each time the home or distance screen appears, so a failed try repeats later in the
    //! round. Counting must never get in the way of play, so any error is ignored.
    function check() as Void {
        if (!$.COUNT_USERS) {
            return;
        }
        try {
            var now = System.getTimer();
            var day = today();
            var api = (new $.CourseLoader()).apiBaseUrl();
            if (api.length() > 0 && isDue(isEnabled(), System.getDeviceSettings().phoneConnected, day, now)) {
                _lastTryMs = now;
                new $.UsagePing(day).send(api);
            }
        } catch (ex) {
        }
    }
}

//! One "opened today" message.
class UsagePing {

    private var _day as Number;

    public function initialize(day as Number) {
        _day = day;
    }

    public function send(api as String) as Void {
        Communications.makeWebRequest(
            api + "/v1/ping",
            UsageCount.params(),
            {
                :method => Communications.HTTP_REQUEST_METHOD_GET,
                :headers => {"User-Agent" => "OpenGolf-Garmin-CIQ/" + APP_VERSION},
                :responseType => Communications.HTTP_RESPONSE_CONTENT_TYPE_JSON
            },
            method(:onReply)
        );
    }

    public function onReply(code as Number, data as Dictionary or String or Null) as Void {
        if (code == 200) {
            UsageCount.markSent(_day);
        }
    }
}
