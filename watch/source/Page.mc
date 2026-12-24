import Toybox.Graphics;
import Toybox.Lang;
import Toybox.Math;
import Toybox.System;
import Toybox.WatchUi;

//! Colors and measurements. Everything is relative to the screen, so the same
//! code draws a 208-pixel and a 454-pixel watch, round or rectangular.
module Theme {
    //! Memory-in-pixel screens show 64 colors and dither the rest; AMOLED
    //! screens spend battery per lit pixel, so surfaces there are nearly black.
    var amoled as Boolean = false;
    var round as Boolean = true;
    var accent as Number = 0xFF5500;
    var surface as Number = 0x555555;
    var muted as Number = 0xAAAAAA;
    var good as Number = 0x55FF55;
    var warn as Number = 0xFFAA00;
    var small as FontType = Graphics.FONT_XTINY;
    var body as FontType = Graphics.FONT_TINY;
    var title as FontType = Graphics.FONT_SMALL;
    var number as FontType = Graphics.FONT_NUMBER_MILD;

    function load() as Void {
        var s = System.getDeviceSettings();
        amoled = (s has :requiresBurnInProtection) && s.requiresBurnInProtection;
        round = s.screenShape != System.SCREEN_SHAPE_RECTANGLE;
        if (amoled) {
            accent = 0xF08A4B;
            surface = 0x262626;
            muted = 0x9E9E9E;
            good = 0x6FD08C;
            warn = 0xFFB74D;
        }
        small = WatchUi.loadResource(Rez.Fonts.Small) as FontResource;
        body = WatchUi.loadResource(Rez.Fonts.Body) as FontResource;
        title = WatchUi.loadResource(Rez.Fonts.Title) as FontResource;
        number = WatchUi.loadResource(Rez.Fonts.Number) as FontResource;
    }

    function level(name) as Number {
        if ("push".equals(name)) { return good; }
        if ("easy".equals(name) || "rest".equals(name)) { return warn; }
        return Graphics.COLOR_WHITE;
    }

    //! Half the visible width at a given height: all of it, or the circle's chord.
    function halfWidth(w as Number, h as Number, y as Number) as Number {
        if (!round) { return w / 2 - w / 32; }
        var r = w / 2;
        var d = y - h / 2;
        if (d < 0) { d = -d; }
        return d >= r ? 0 : Math.sqrt(r * r - d * d).toNumber() - w / 40;
    }
}

function str(id as ResourceId) as String {
    return WatchUi.loadResource(id) as String;
}

function max(a as Number, b as Number) as Number {
    return a > b ? a : b;
}

function thousands(n as Number) as String {
    var a = n < 0 ? -n : n;
    var s = a >= 1000 ? (a / 1000).format("%d") + "," + (a % 1000).format("%03d") : a.format("%d");
    return n < 0 ? "-" + s : s;
}

//! One piece of a page: text, a big number, a button, or a pair of buttons.
class Block {
    enum { TEXT, NUMBER, ROW, PAIR, GAP }

    var type as Number;
    var text as String;
    var sub as String? = null;       // ROW: a second, smaller line; PAIR: the left button's label
    var color as Number;
    var font as FontType;
    var ids as Array;                // what act() receives, one per button
    var y as Number = 0;
    var h as Number = 0;
    var lines as Array<Rtl.Line> = [] as Array<Rtl.Line>;
    var subLines as Array<Rtl.Line> = [] as Array<Rtl.Line>;

    function initialize(type_ as Number, text_ as String, color_ as Number, font_ as FontType, ids_ as Array) {
        type = type_;
        text = text_;
        color = color_;
        font = font_;
        ids = ids_;
    }

    static function title(t as String, color as Number) as Block { return new Block(TEXT, t, color, Theme.title, []); }
    static function para(t as String) as Block { return new Block(TEXT, t, Graphics.COLOR_WHITE, Theme.body, []); }
    static function note(t as String) as Block { return new Block(TEXT, t, Theme.muted, Theme.small, []); }
    static function number(t as String) as Block { return new Block(NUMBER, t, Graphics.COLOR_WHITE, Theme.number, []); }
    static function gap() as Block { return new Block(GAP, "", 0, Theme.small, []); }

    static function row(t as String, sub as String?, id) as Block {
        var b = new Block(ROW, t, Graphics.COLOR_WHITE, Theme.body, [id]);
        b.sub = sub;
        return b;
    }

    static function pair(right as String, rightId, left as String, leftId) as Block {
        var b = new Block(PAIR, right, Graphics.COLOR_WHITE, Theme.body, [rightId, leftId]);
        b.sub = left;
        return b;
    }
}

//! The base of every screen: a column of blocks that scrolls, with one button
//! in focus. Works with buttons only (UP, DOWN, START), touch only, or both.
//!
//! Battery: nothing animates and no timer runs; it redraws only after input
//! or when an answer arrives.
class Page extends WatchUi.View {
    hidden var blocks as Array<Block>? = null;
    hidden var stops as Array<Array<Number> > = [] as Array<Array<Number> >;  // [block, button] in order
    hidden var focus as Number = -1;
    hidden var scroll as Number = 0;
    hidden var height as Number = 0;
    hidden var w as Number = 0;
    hidden var h as Number = 0;

    function initialize() {
        View.initialize();
    }

    //! What the page shows right now. Called again after changed().
    function build() as Array<Block> { return [] as Array<Block>; }

    //! A button was pressed.
    function act(id) as Void {}

    //! Extra drawing over the blocks (the calorie ring).
    function overlay(dc as Dc) as Void {}

    function changed() as Void {
        blocks = null;
        WatchUi.requestUpdate();
    }

    //! New content from the top, not where the old one was scrolled to.
    function restart() as Void {
        focus = -1;
        scroll = 0;
        changed();
    }

    hidden function layout(dc as Dc) as Void {
        w = dc.getWidth();
        h = dc.getHeight();
        var all = build();
        var pad = w / 40;
        var textW = Theme.round ? w * 76 / 100 : w * 90 / 100;
        var y = Theme.round ? h * 15 / 100 : h * 6 / 100;
        stops = [] as Array<Array<Number> >;
        for (var i = 0; i < all.size(); i++) {
            var b = all[i];
            var lh = dc.getFontHeight(b.font);
            b.y = y;
            if (b.type == Block.TEXT || b.type == Block.NUMBER) {
                // The first lines sit where a round screen is narrow.
                var room = Theme.round && y < h / 4 ? 2 * Theme.halfWidth(w, h, y + lh / 2) - pad * 2 : textW;
                b.lines = Rtl.wrap(dc, b.font, b.text, room < textW ? room : textW);
                b.h = b.lines.size() * lh;
                y += b.h + pad;
            } else if (b.type == Block.GAP) {
                y += pad * 2;
            } else {
                var inner = b.type == Block.PAIR ? textW / 2 - pad * 3 : textW - pad * 2;
                var sh = dc.getFontHeight(Theme.small);
                b.lines = b.type == Block.PAIR
                    ? [Rtl.fit(dc, b.font, b.text, inner)] as Array<Rtl.Line>
                    : Rtl.wrap(dc, b.font, b.text, inner);
                b.subLines = b.sub == null ? [] as Array<Rtl.Line>
                    : [Rtl.fit(dc, b.type == Block.PAIR ? b.font : Theme.small, b.sub as String, inner)] as Array<Rtl.Line>;
                b.h = b.lines.size() * lh + (b.type == Block.ROW ? b.subLines.size() * sh : 0) + pad * 3;
                y += b.h + pad;
                for (var j = 0; j < b.ids.size(); j++) { stops.add([i, j] as Array<Number>); }
            }
        }
        height = y + (Theme.round ? h * 12 / 100 : h * 4 / 100);
        blocks = all;
        if (focus >= stops.size()) { focus = stops.size() - 1; }
        if (focus < 0 && stops.size() > 0) {
            var first = all[stops[0][0]];
            if (first.y + first.h / 2 <= h) { focus = 0; }  // START must do something as soon as a button shows
        }
        clamp();
    }

    hidden function clamp() as Void {
        var max = height - h;
        if (scroll > max) { scroll = max; }
        if (scroll < 0) { scroll = 0; }
    }

    function onUpdate(dc as Dc) as Void {
        if (blocks == null) { layout(dc); }
        dc.setColor(Graphics.COLOR_WHITE, Graphics.COLOR_BLACK);
        dc.clear();
        if (dc has :setAntiAlias) { dc.setAntiAlias(true); }
        var all = blocks as Array<Block>;
        for (var i = 0; i < all.size(); i++) {
            var b = all[i];
            var y = b.y - scroll;
            if (y + b.h < 0 || y > h || b.type == Block.GAP) { continue; }
            if (b.type == Block.ROW || b.type == Block.PAIR) {
                drawButtons(dc, b, i, y);
            } else {
                dc.setColor(b.color, Graphics.COLOR_TRANSPARENT);
                drawLines(dc, b.lines, b.font, w / 2, y);
            }
        }
        overlay(dc);
        drawScrollMark(dc);
    }

    hidden function drawLines(dc as Dc, lines as Array<Rtl.Line>, font as FontType, x as Number, y as Number) as Void {
        var lh = dc.getFontHeight(font);
        for (var i = 0; i < lines.size(); i++) { lines[i].draw(dc, x, y + i * lh, font, true); }
    }

    hidden function drawButtons(dc as Dc, b as Block, index as Number, y as Number) as Void {
        var pad = w / 40;
        var half = Theme.round ? w * 41 / 100 : w * 47 / 100;
        // On a round screen a button near the edge narrows with the glass, but
        // never below its own text.
        var room = Theme.halfWidth(w, h, y + b.h / 2);
        var need = b.type == Block.PAIR ? half * 3 / 4 : pad * 2;
        if (b.type == Block.ROW) {
            for (var i = 0; i < b.lines.size(); i++) { need = max(need, b.lines[i].width / 2 + pad * 2); }
            for (var i = 0; i < b.subLines.size(); i++) { need = max(need, b.subLines[i].width / 2 + pad * 2); }
        }
        if (room < half) { half = max(room, need); }
        for (var j = 0; j < b.ids.size(); j++) {
            var on = focus >= 0 && stops[focus][0] == index && stops[focus][1] == j;
            var x0 = w / 2 - half;
            var bw = half * 2;
            if (b.type == Block.PAIR) {
                bw = half - pad / 2;
                if (j == 0) { x0 = w / 2 + pad / 2; }  // the first one is on the right
            }
            dc.setColor(on ? Theme.accent : Theme.surface, Graphics.COLOR_TRANSPARENT);
            dc.fillRoundedRectangle(x0, y, bw, b.h, w / 16);
            dc.setColor(on ? Graphics.COLOR_BLACK : Graphics.COLOR_WHITE, Graphics.COLOR_TRANSPARENT);
            var ty = y + pad * 3 / 2;
            if (b.type == Block.PAIR) {
                drawLines(dc, j == 0 ? b.lines : b.subLines, b.font, x0 + bw / 2, ty);
            } else {
                drawLines(dc, b.lines, b.font, w / 2, ty);
                if (!on) { dc.setColor(Theme.amoled ? Theme.muted : Graphics.COLOR_WHITE, Graphics.COLOR_TRANSPARENT); }
                drawLines(dc, b.subLines, Theme.small, w / 2, ty + b.lines.size() * dc.getFontHeight(b.font));
            }
        }
    }

    //! Shows there is more below or above, along the screen's own edge.
    hidden function drawScrollMark(dc as Dc) as Void {
        if (height <= h + h / 20) { return; }
        var part = scroll.toFloat() / (height - h);
        dc.setPenWidth(w / 64 + 1);
        dc.setColor(Theme.muted, Graphics.COLOR_TRANSPARENT);
        if (Theme.round) {
            // A short arc that travels from 15 degrees above to 15 below three o'clock.
            var a = 15 - (part * 30).toNumber();
            dc.drawArc(w / 2, h / 2, w / 2 - w / 64 - 1, Graphics.ARC_CLOCKWISE, a + 5, a - 5);
        } else {
            var len = h / 8;
            var y = h / 4 + (part * (h / 2 - len)).toNumber();
            dc.drawLine(w - w / 64 - 1, y, w - w / 64 - 1, y + len);
        }
        dc.setPenWidth(1);
    }

    //! One step down (1) or up (-1): to the next button if it is close, otherwise scroll the text.
    function move(step as Number) as Void {
        if (blocks == null) { return; }
        var next = focus + step;
        // With nothing in focus yet, the next button may be below or above what is on screen.
        if (next >= 0 && next < stops.size()) {
            var b = (blocks as Array<Block>)[stops[next][0]];
            var target = b.y + b.h / 2 - h / 2;
            var far = target - scroll;
            if (far < 0) { far = -far; }
            if (far <= h * 60 / 100) {
                focus = next;
                scroll = target;
                clamp();
                WatchUi.requestUpdate();
                return;
            }
        }
        scroll += step * h * 55 / 100;
        clamp();
        WatchUi.requestUpdate();
    }

    function press() as Void {
        if (focus >= 0 && focus < stops.size() && blocks != null) {
            var s = stops[focus];
            act((blocks as Array<Block>)[s[0]].ids[s[1]]);
        }
    }

    function tap(x as Number, y as Number) as Void {
        if (blocks == null) { return; }
        for (var i = 0; i < stops.size(); i++) {
            var b = (blocks as Array<Block>)[stops[i][0]];
            var top = b.y - scroll;
            if (y < top || y > top + b.h) { continue; }
            if (b.type == Block.PAIR && (x > w / 2) != (stops[i][1] == 0)) { continue; }
            focus = i;
            WatchUi.requestUpdate();
            press();
            return;
        }
    }

    //! Leaving with BACK. True when the page handled it itself.
    function back() as Boolean { return false; }
}

class PageDelegate extends WatchUi.BehaviorDelegate {
    hidden var page as Page;

    function initialize(p as Page) {
        BehaviorDelegate.initialize();
        page = p;
    }

    function onNextPage() as Boolean {
        page.move(1);
        return true;
    }

    function onPreviousPage() as Boolean {
        page.move(-1);
        return true;
    }

    //! START. Not onSelect(), which a tap anywhere also triggers on touch models.
    function onKey(e as WatchUi.KeyEvent) as Boolean {
        if (e.getKey() == WatchUi.KEY_ENTER) {
            page.press();
            return true;
        }
        return false;
    }

    function onTap(e as WatchUi.ClickEvent) as Boolean {
        var at = e.getCoordinates();
        page.tap(at[0], at[1]);
        return true;
    }

    function onBack() as Boolean {
        return page.back();
    }
}

function open(page as Page) as Void {
    WatchUi.pushView(page, new PageDelegate(page), WatchUi.SLIDE_IMMEDIATE);
}

function swap(page as Page) as Void {
    WatchUi.switchToView(page, new PageDelegate(page), WatchUi.SLIDE_IMMEDIATE);
}
