import Toybox.Application;
import Toybox.Graphics;
import Toybox.Lang;
import Toybox.WatchUi;

//! Score so far, on the watch face's glance loop. A glance gets a small slice of
//! memory and can't see the rest of the app, so it reads the two numbers the
//! round leaves in storage rather than the course or the scorecard.
(:glance)
class GolfGlance extends WatchUi.GlanceView {

    public function initialize() {
        GlanceView.initialize();
    }

    public function onUpdate(dc as Dc) as Void {
        dc.setColor(Graphics.COLOR_BLACK, Graphics.COLOR_BLACK);
        dc.clear();

        var h = dc.getHeight();
        var thru = Storage.getValue("thru");
        var toPar = Storage.getValue("toPar");
        var courseName = Storage.getValue("courseName");
        var title = courseName instanceof String && courseName.length() > 0 ? courseName : "OpenGolf";
        var line = "No round in progress";
        if (thru instanceof Number && toPar instanceof Number) {
            line = thru == 0
                ? "Round started"
                : (toPar == 0 ? "E" : (toPar > 0 ? "+" + toPar : toPar.toString())) + " thru " + thru;
        }

        dc.setColor(Graphics.COLOR_GREEN, Graphics.COLOR_TRANSPARENT);
        dc.drawText(0, (h * 0.28f).toNumber(), Graphics.FONT_GLANCE, title,
            Graphics.TEXT_JUSTIFY_LEFT | Graphics.TEXT_JUSTIFY_VCENTER);
        dc.setColor(Graphics.COLOR_WHITE, Graphics.COLOR_TRANSPARENT);
        dc.drawText(0, (h * 0.72f).toNumber(), Graphics.FONT_GLANCE, line,
            Graphics.TEXT_JUSTIFY_LEFT | Graphics.TEXT_JUSTIFY_VCENTER);
    }
}
