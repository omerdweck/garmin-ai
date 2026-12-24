import Toybox.Graphics;
import Toybox.Lang;

//! Lays out Hebrew lines, including ones with English words and numbers.
//!
//! The system reverses a purely Hebrew word correctly, but treats a whole
//! line as left-to-right, so "ה-HRV ירד" comes out in the wrong order. Here
//! a line is cut into runs of one direction each and we place the runs from
//! right to left ourselves.
(:glance)
module Rtl {

    //! One laid-out line: the runs in reading order, and their widths.
    class Line {
        var runs as Array<String>;
        var widths as Array<Number>;
        var width as Number = 0;

        function initialize(dc as Dc, font as FontType, text as String) {
            runs = split(text);
            widths = [] as Array<Number>;
            for (var i = 0; i < runs.size(); i++) {
                var w = dc.getTextWidthInPixels(runs[i], font);
                widths.add(w);
                width += w;
            }
        }

        //! `x` is the line's center, or its right edge when `centered` is false.
        function draw(dc as Dc, x as Number, y as Number, font as FontType, centered as Boolean) as Void {
            var at = centered ? x + width / 2 : x;
            for (var i = 0; i < runs.size(); i++) {
                at -= widths[i];
                if (!runs[i].equals(" ")) {
                    dc.drawText(at, y, font, runs[i], Graphics.TEXT_JUSTIFY_LEFT);
                }
            }
        }
    }

    const HEBREW = 0;
    const LATIN = 1;
    const DIGIT = 2;
    const OTHER = 3;

    function kind(c as Number) as Number {
        if (c >= 0x5D0 && c <= 0x5EA) { return HEBREW; }
        if ((c >= 65 && c <= 90) || (c >= 97 && c <= 122)) { return LATIN; }
        if (c >= 48 && c <= 57) { return DIGIT; }
        return OTHER;
    }

    //! Cuts a line into runs, in reading order. Punctuation between two parts
    //! of one number or English phrase ("5:10", "Body Battery") stays inside.
    function split(text as String) as Array<String> {
        var chars = text.toCharArray();
        var out = [] as Array<String>;
        var n = chars.size();
        var i = 0;
        while (i < n) {
            var k = kind(chars[i].toNumber());
            if (k == HEBREW) {
                var s = "";
                while (i < n && kind(chars[i].toNumber()) == HEBREW) {
                    s += chars[i];
                    i++;
                }
                out.add(s);
            } else if (k == OTHER) {
                out.add(mirror(chars[i]));
                i++;
            } else {
                var s = "";
                var latin = false;
                while (i < n) {
                    k = kind(chars[i].toNumber());
                    if (k == LATIN || k == DIGIT) {
                        latin = latin || k == LATIN;
                        s += chars[i];
                        i++;
                        continue;
                    }
                    if (k == OTHER && chars[i] == '%') {
                        s += chars[i];
                        i++;
                        continue;
                    }
                    // Two bare numbers with a space between them are two runs.
                    if (k == OTHER && i + 1 < n && (chars[i] != ' ' || latin)) {
                        var next = kind(chars[i + 1].toNumber());
                        if (next == LATIN || next == DIGIT) {
                            s += chars[i];
                            i++;
                            continue;
                        }
                    }
                    break;
                }
                out.add(s);
            }
        }
        return out;
    }

    function mirror(c as Char) as String {
        if (c == '(') { return ")"; }
        if (c == ')') { return "("; }
        if (c == '[') { return "]"; }
        if (c == ']') { return "["; }
        return c.toString();
    }

    //! Breaks text into lines no wider than `width`.
    function wrap(dc as Dc, font as FontType, text as String, width as Number) as Array<Line> {
        var lines = [] as Array<Line>;
        var space = dc.getTextWidthInPixels(" ", font);
        var rest = text;
        while (rest != null) {
            var nl = rest.find("\n");
            var paragraph = nl == null ? rest : rest.substring(0, nl) as String;
            rest = nl == null ? null : rest.substring(nl + 1, rest.length());
            var line = "";
            var used = 0;
            while (paragraph.length() > 0) {
                var sp = paragraph.find(" ");
                var word = sp == null ? paragraph : paragraph.substring(0, sp) as String;
                paragraph = sp == null ? "" : paragraph.substring(sp + 1, paragraph.length()) as String;
                if (word.length() == 0) { continue; }
                var w = dc.getTextWidthInPixels(word, font);
                if (line.length() > 0 && used + space + w > width) {
                    lines.add(new Line(dc, font, line));
                    line = word;
                    used = w;
                } else {
                    used += (line.length() > 0 ? space : 0) + w;
                    line = line.length() > 0 ? line + " " + word : word;
                }
            }
            lines.add(new Line(dc, font, line));
        }
        return lines;
    }

    //! The text on one line, shortened with "…" if it doesn't fit.
    function fit(dc as Dc, font as FontType, text as String, width as Number) as Line {
        if (dc.getTextWidthInPixels(text, font) <= width) { return new Line(dc, font, text); }
        var end = text.length();
        while (end > 1 && dc.getTextWidthInPixels(text.substring(0, end) + "…", font) > width) { end--; }
        return new Line(dc, font, text.substring(0, end) + "…");
    }
}
