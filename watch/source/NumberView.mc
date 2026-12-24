import Toybox.Graphics;
import Toybox.Lang;
import Toybox.WatchUi;

//! Any amount of calories. UP and DOWN change it by 50, a swipe by 200; on a
//! touch screen the top and the bottom are + and -, and the middle confirms.
class NumberView extends WatchUi.View {
    const MIN = 50;
    const MAX = 3000;
    var value as Number;

    function initialize(start as Number) {
        View.initialize();
        value = 0;
        change(start);
    }

    static function push(start as Number) as Void {
        var v = new NumberView(start);
        WatchUi.pushView(v, new NumberDelegate(v), WatchUi.SLIDE_IMMEDIATE);
    }

    function change(by as Number) as Void {
        value += by;
        if (value < MIN) { value = MIN; }
        if (value > MAX) { value = MAX; }
        WatchUi.requestUpdate();
    }

    function onUpdate(dc as Dc) as Void {
        var w = dc.getWidth();
        var h = dc.getHeight();
        dc.setColor(Graphics.COLOR_WHITE, Graphics.COLOR_BLACK);
        dc.clear();
        if (dc has :setAntiAlias) { dc.setAntiAlias(true); }
        var c = Graphics.TEXT_JUSTIFY_CENTER | Graphics.TEXT_JUSTIFY_VCENTER;
        // Plus and minus are drawn, so they are the same size on every model.
        var s = w / 18;
        dc.setPenWidth(w / 50);
        dc.setColor(Theme.accent, Graphics.COLOR_TRANSPARENT);
        dc.drawLine(w / 2 - s, h * 15 / 100, w / 2 + s, h * 15 / 100);
        dc.drawLine(w / 2, h * 15 / 100 - s, w / 2, h * 15 / 100 + s);
        dc.drawLine(w / 2 - s, h * 87 / 100, w / 2 + s, h * 87 / 100);
        dc.setPenWidth(1);
        dc.setColor(Graphics.COLOR_WHITE, Graphics.COLOR_TRANSPARENT);
        dc.drawText(w / 2, h * 38 / 100, Theme.number, thousands(value), c);
        var bh = dc.getFontHeight(Theme.body) * 3 / 2;
        var by = h * 65 / 100;
        dc.setColor(Theme.accent, Graphics.COLOR_TRANSPARENT);
        dc.fillRoundedRectangle(w * 22 / 100, by - bh / 2, w * 56 / 100, bh, w / 16);
        dc.setColor(Graphics.COLOR_BLACK, Graphics.COLOR_TRANSPARENT);
        var line = Rtl.fit(dc, Theme.body, str(Rez.Strings.LogIt), w * 52 / 100);
        line.draw(dc, w / 2, by - dc.getFontHeight(Theme.body) / 2, Theme.body, true);
    }

    function confirm() as Void {
        Model.log(value);
        buzz();
        WatchUi.popView(WatchUi.SLIDE_IMMEDIATE);
    }
}

class NumberDelegate extends WatchUi.InputDelegate {
    hidden var view as NumberView;

    function initialize(v as NumberView) {
        InputDelegate.initialize();
        view = v;
    }

    function onKey(e as WatchUi.KeyEvent) as Boolean {
        var k = e.getKey();
        if (k == WatchUi.KEY_UP) { view.change(50); }
        else if (k == WatchUi.KEY_DOWN) { view.change(-50); }
        else if (k == WatchUi.KEY_ENTER) { view.confirm(); }
        else { return false; }
        return true;
    }

    function onSwipe(e as WatchUi.SwipeEvent) as Boolean {
        var d = e.getDirection();
        if (d == WatchUi.SWIPE_UP) { view.change(200); }
        else if (d == WatchUi.SWIPE_DOWN) { view.change(-200); }
        else { return false; }
        return true;
    }

    function onTap(e as WatchUi.ClickEvent) as Boolean {
        var y = e.getCoordinates()[1];
        var h = Toybox.System.getDeviceSettings().screenHeight;
        if (y < h * 28 / 100) { view.change(50); }
        else if (y > h * 78 / 100) { view.change(-50); }
        else if (y > h * 54 / 100) { view.confirm(); }
        return true;
    }
}
