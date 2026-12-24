import Toybox.Application;
import Toybox.Graphics;
import Toybox.Lang;
import Toybox.System;
import Toybox.WatchUi;

//! The line in the glance list. Draws only what is already on the watch:
//! scrolling past it must not wake the phone connection.
(:glance)
class Glance extends WatchUi.GlanceView {
    function initialize() {
        GlanceView.initialize();
    }

    function onUpdate(dc as Dc) as Void {
        var font = Application.loadResource(Rez.Fonts.Small) as FontResource;
        // The glass curves away at the right end of the line.
        var round = System.getDeviceSettings().screenShape != System.SCREEN_SHAPE_RECTANGLE;
        var w = dc.getWidth() * (round ? 85 : 98) / 100;
        var lh = dc.getFontHeight(font);
        var home = Store.homeToday();
        var first;
        var second = null;
        if (!Store.linked()) {
            first = Application.loadResource(Rez.Strings.GlanceLink) as String;
        } else if (home == null) {
            first = Application.loadResource(Rez.Strings.GlanceOpen) as String;
        } else {
            first = home["line"] as String;
            var cal = home["cal"] as Dictionary?;
            if (cal != null && cal["on"] == true) {
                var left = (cal["target"] as Number) - (cal["eaten"] as Number) - Store.waitingToday();
                second = left >= 0
                    ? (Application.loadResource(Rez.Strings.GlanceLeft) as String) + " " + left.format("%d")
                    : (Application.loadResource(Rez.Strings.GlanceOver) as String) + " " + (-left).format("%d");
            }
        }
        dc.setColor(Graphics.COLOR_WHITE, Graphics.COLOR_TRANSPARENT);
        var lines = Rtl.wrap(dc, font, first, w);
        var max = second == null ? 2 : (dc.getHeight() >= lh * 3 ? 2 : 1);
        if (lines.size() > max) { lines = lines.slice(0, max) as Array<Rtl.Line>; }
        var y = (dc.getHeight() - lh * (lines.size() + (second == null ? 0 : 1))) / 2;
        for (var i = 0; i < lines.size(); i++) {
            lines[i].draw(dc, w, y, font, false);
            y += lh;
        }
        if (second != null) {
            dc.setColor(Graphics.COLOR_LT_GRAY, Graphics.COLOR_TRANSPARENT);
            Rtl.fit(dc, font, second, w).draw(dc, w, y, font, false);
        }
    }
}
